"""币安综合衍生品 6 维微观结构 + AI 多空扫描矩阵（严格零未来函数，覆盖加密主流合约 / 美股商品永续 / Binance Alpha）。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.venues.perps.binance_perp import (
    BinanceFuturesClient,
    BinanceOptionsAndAlphaClient,
)
from quant_system.io_utils import atomic_write_json
from quant_system.runtime_config import (
    DEFAULT_CRYPTO_UNIVERSE,
    DEFAULT_TRADFI_PERP_UNIVERSE,
    load_runtime_config,
)
from quant_system.symbol_names import cn_name

VALID_SCAN_POOLS = ("crypto_major", "tradfi_perps", "binance_alpha")
_OPTION_UNDERLYINGS = {"BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "XAUUSDT", "XAGUSDT"}


def _classify_oi_price_quadrant(price_chg_pct: float, oi_chg_pct: float) -> tuple[str, float]:
    """OI × 价格变动四象限判定（返回象限标签与方向分数贡献 -15..+15）。"""
    if price_chg_pct >= 0.4 and oi_chg_pct >= 0.5:
        return "LONG_BUILDUP", 14.0
    if price_chg_pct <= -0.4 and oi_chg_pct >= 0.5:
        return "SHORT_BUILDUP", -14.0
    if price_chg_pct >= 0.4 and oi_chg_pct <= -0.5:
        return "SHORT_COVERING", 4.0
    if price_chg_pct <= -0.4 and oi_chg_pct <= -0.5:
        return "LONG_LIQUIDATION", -3.0
    return "NEUTRAL_CHOP", 0.0


def _compute_technical_trend_metrics(closes: list[float], highs: list[float], lows: list[float]) -> dict[str, float]:
    """基于已收盘 K 线（严格不含当前未完结 bar）计算动量、Z-Score 与 ATR 波动率百分比。"""
    n = len(closes)
    if n < 15:
        return {"ret_12_pct": 0.0, "ret_48_pct": 0.0, "rsi14": 50.0, "atr_pct": 1.5, "zscore_24": 0.0}
    c_now = closes[-1]
    c_12 = closes[-13] if n >= 13 else closes[0]
    c_48 = closes[-49] if n >= 49 else closes[0]
    ret_12 = ((c_now / c_12) - 1.0) * 100.0 if c_12 > 0 else 0.0
    ret_48 = ((c_now / c_48) - 1.0) * 100.0 if c_48 > 0 else 0.0

    # Wilder-style simple RSI(14)
    gains = []
    losses = []
    for i in range(max(1, n - 14), n):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))
    avg_g = sum(gains) / max(1, len(gains))
    avg_l = sum(losses) / max(1, len(losses))
    if avg_l <= 1e-12:
        rsi14 = 75.0 if avg_g > 0 else 50.0
    else:
        rs = avg_g / avg_l
        rsi14 = 100.0 - (100.0 / (1.0 + rs))

    # ATR%(14)
    trs = []
    for i in range(max(1, n - 14), n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    atr_pct = ((sum(trs) / max(1, len(trs))) / c_now * 100.0) if c_now > 0 else 1.5

    # Z-Score(24)
    win = closes[-24:] if n >= 24 else closes
    mean_w = sum(win) / len(win)
    var_w = sum((x - mean_w) ** 2 for x in win) / max(1, len(win))
    std_w = math.sqrt(var_w)
    z24 = (c_now - mean_w) / std_w if std_w > 1e-12 else 0.0

    return {
        "ret_12_pct": round(ret_12, 2),
        "ret_48_pct": round(ret_48, 2),
        "rsi14": round(rsi14, 1),
        "atr_pct": round(max(0.35, min(12.0, atr_pct)), 2),
        "zscore_24": round(z24, 2),
    }


def _score_futures_row(
    *,
    symbol: str,
    underlying_type: str,
    prem: dict[str, Any],
    tik: dict[str, Any],
    oi: dict[str, Any],
    taker: dict[str, Any],
    tech: dict[str, float],
    opt_iv: dict[str, Any] | None,
    llm_bias: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """综合 6 维微观结构因子与可选 AI 催化信号，输出多空方向分数 [-100, +100] 与 5 态执行动作。"""
    mark = float(prem.get("mark_price") or tik.get("last_price") or 0.0)
    fr_pct = float(prem.get("last_funding_pct") or 0.0)
    ann_funding = float(prem.get("annualized_funding_pct") or 0.0)
    basis_bps = float(prem.get("basis_bps") or 0.0)
    oi_chg = float(oi.get("oi_change_pct") or 0.0)
    taker_ratio = float(taker.get("window_ratio") or 1.0)
    chg_24h = float(tik.get("price_change_pct") or tech.get("ret_12_pct") or 0.0)
    vol_24h = float(tik.get("quote_volume_usd") or 0.0)

    quadrant, oi_score = _classify_oi_price_quadrant(float(tech.get("ret_12_pct") or chg_24h), oi_chg)

    # 1) 趋势动量维 (-28..+28)
    mom_raw = (float(tech["ret_12_pct"]) * 2.2) + (float(tech["ret_48_pct"]) * 0.9)
    mom_score = max(-28.0, min(28.0, mom_raw))

    # 2) CVD 主动买卖失衡维 (-22..+22)
    cvd_delta = taker_ratio - 1.0
    cvd_score = max(-22.0, min(22.0, cvd_delta * 45.0))

    # 3) 资金费率逆向拥挤修正 (-20..+20)
    funding_score = 0.0
    if ann_funding >= 35.0:
        funding_score = -max(-20.0, min(20.0, (ann_funding - 25.0) * 0.35))
    elif ann_funding <= -15.0:
        funding_score = max(0.0, min(20.0, (-ann_funding - 10.0) * 0.40))

    # 4) 期货-现货基差修正 (-10..+10)
    basis_score = max(-10.0, min(10.0, basis_bps * 0.15))

    # 5) 期权偏度恐惧/贪婪逆向微调 (-10..+10)
    skew_pct = opt_iv.get("skew_25d_pct") if isinstance(opt_iv, dict) else None
    opt_score = 0.0
    if skew_pct is not None:
        if float(skew_pct) >= 8.0 and tech["rsi14"] <= 35.0:
            opt_score = 6.0  # 恐慌高偏度+超卖
        elif float(skew_pct) <= -5.0 and tech["rsi14"] >= 72.0:
            opt_score = -6.0

    # 6) LLM 叙事/宏观催化覆盖
    llm_adj = 0.0
    llm_light = "RULE"
    llm_note = ""
    if isinstance(llm_bias, dict):
        llm_adj = max(-15.0, min(15.0, float(llm_bias.get("bias_score", 0.0) or 0.0)))
        llm_light = str(llm_bias.get("light") or "RULE").upper()
        llm_note = str(llm_bias.get("note") or "")

    direction_score = max(-100.0, min(100.0, round(mom_score + oi_score + cvd_score + funding_score + basis_score + opt_score + llm_adj, 1)))
    conviction = round(min(100.0, abs(direction_score) * 1.15 + (10.0 if quadrant in {"LONG_BUILDUP", "SHORT_BUILDUP"} else 0.0)), 1)

    # 五态信号判定：LONG / SHORT / CARRY_ARB / HOLD / VETO
    is_tradfi = underlying_type in {"EQUITY", "COMMODITY", "INDEX", "PREMARKET", "HK_EQUITY", "KR_EQUITY", "CN_EQUITY"}
    carry_eligible = (not is_tradfi) and ann_funding >= 20.0 and taker_ratio < 1.25
    atr_pct = float(tech.get("atr_pct") or 1.5)
    stop_dist_pct = round(max(1.2, min(8.0, atr_pct * 2.0)), 2)

    if llm_light == "RED" or (abs(fr_pct) >= 0.15 and not carry_eligible):
        signal = "VETO"
        rec_lev = 1
    elif carry_eligible and direction_score < 28.0:
        signal = "CARRY_ARB"
        rec_lev = 2
    elif direction_score >= 22.0 and cvd_score >= -4.0:
        signal = "LONG"
        rec_lev = 2 if is_tradfi else (5 if conviction >= 65 else 3)
    elif direction_score <= -22.0 and cvd_score <= 4.0:
        signal = "SHORT"
        rec_lev = 2 if is_tradfi else (5 if conviction >= 65 else 3)
    else:
        signal = "HOLD"
        rec_lev = 3 if not is_tradfi else 2

    quad_zh = {
        "LONG_BUILDUP": "多头增仓",
        "SHORT_BUILDUP": "空头增仓",
        "SHORT_COVERING": "空头回补",
        "LONG_LIQUIDATION": "多头清算",
        "NEUTRAL_CHOP": "震荡换手",
    }.get(quadrant, quadrant)

    rationale = (
        f"{quad_zh}(OI{oi_chg:+.1f}%) · 费率{fr_pct:+.4f}%({ann_funding:+.1f}%/年) · "
        f"CVD量比 {taker_ratio:.2f} · 1hRSI {tech['rsi14']:.0f} · ATR {atr_pct:.2f}%"
    )
    if llm_note:
        rationale = f"{rationale} · AI:{llm_note[:60]}"

    return {
        "symbol": symbol,
        "cn_name": cn_name(symbol) or cn_name(symbol.replace("USDT", "")) or symbol,
        "underlying_type": underlying_type,
        "asset_class": "TRADFI_PERP" if is_tradfi else "CRYPTO_PERP",
        "mark_price": round(mark, 6 if mark < 10 else 4),
        "basis_bps": round(basis_bps, 2),
        "change_24h_pct": round(chg_24h, 2),
        "volume_24h_usd": round(vol_24h, 0),
        "funding_rate_pct": round(fr_pct, 4),
        "annualized_funding_pct": round(ann_funding, 2),
        # 原有评分字段可能是缺报时的零值或折算值；只读展示另存未经折算的单期观测。
        "observed_funding_pct": prem.get("observed_funding_pct"),
        "observed_mark_price": prem.get("observed_mark_price"),
        "observed_basis_bps": prem.get("observed_basis_bps"),
        "observed_open_interest_usd": oi.get("observed_open_interest_usd", oi.get("open_interest_usd") or None),
        "funding_rate_verified": prem.get("observed_funding_pct") is not None,
        "funding_interval_sec": prem.get("observed_funding_interval_sec", prem.get("funding_interval_sec")),
        "open_interest_usd": round(float(oi.get("open_interest_usd") or 0.0), 0),
        "oi_change_pct": round(oi_chg, 2),
        "oi_quadrant": quadrant,
        "taker_ratio": round(taker_ratio, 3),
        "rsi14": tech["rsi14"],
        "atr_pct": atr_pct,
        "options_atm_iv_pct": opt_iv.get("atm_iv_pct") if isinstance(opt_iv, dict) else None,
        "options_skew_25d_pct": skew_pct,
        "direction_score": direction_score,
        "conviction": conviction,
        "signal": signal,
        "recommended_leverage": rec_lev,
        "suggested_stop_pct": stop_dist_pct,
        "llm_light": llm_light,
        "rationale": rationale,
    }


def _fetch_llm_crypto_overlay(
    items: list[dict[str, Any]],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """可选使用用户配置的 2026 LLM 对前 5 大高 conviction 标的做叙事风控覆核（无密钥时静默跳过 $0）。"""
    try:
        from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime

        rt = load_runtime_config(runtime_config_path)
        if not rt.llm_enabled:
            return {}
        resolved = resolve_llm_runtime(cfg=rt, secrets_path=secrets_path)
        if not resolved.get("ready"):
            return {}
        top_summary = [
            {
                "symbol": x["symbol"],
                "type": x["asset_class"],
                "chg24": x["change_24h_pct"],
                "ann_funding": x["annualized_funding_pct"],
                "oi_quad": x["oi_quadrant"],
                "taker_ratio": x["taker_ratio"],
                "dir_score": x["direction_score"],
            }
            for x in items[:5]
        ]
        prompt = (
            "你是加密货币与美股永续衍生品定量风控官。根据以下 6 维微观结构快照（严格无未来数据），"
            "只输出纯 JSON 字典，key 为 symbol，value 为 {\"light\":\"GREEN|YELLOW|RED\",\"bias_score\":-15..15,\"note\":\"<=25字中文简评\"}。\n"
            f"数据：{json.dumps(top_summary, ensure_ascii=False)}"
        )
        res = call_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            cfg=rt,
            secrets_path=secrets_path,
            max_tokens=450,
            temperature=0.1,
        )
        raw_txt = str(res.get("content") or "").strip()
        if "{" in raw_txt and "}" in raw_txt:
            raw_txt = raw_txt[raw_txt.find("{") : raw_txt.rfind("}") + 1]
        parsed = json.loads(raw_txt)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


_DEFAULT_SAVE_SENTINEL = Path("__USE_VENUE_SCAN_PATH__")


def scan_crypto_omni_matrix(
    *,
    venue: str | None = None,
    pool_mode: str = "crypto_major",
    use_llm: bool = False,
    limit: int = 12,
    save_path: Path | None = _DEFAULT_SAVE_SENTINEL,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    adapter: Any = None,
    futures_client: BinanceFuturesClient | None = None,
    options_client: BinanceOptionsAndAlphaClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """基于 PrismCore 统一多所协议扫描衍生品矩阵（Binance / Bybit / OKX 严格隔离，零跨所串台）。"""
    from quant_system.paths import crypto_scan_path
    from quant_system.venues.perps.registry import get_exchange_profile, get_omni_adapter

    mode = str(pool_mode or "crypto_major").strip().lower()
    if mode not in VALID_SCAN_POOLS:
        mode = "crypto_major"
    ref_now = now or datetime.now(timezone.utc)
    rt_cfg = load_runtime_config(runtime_config_path)

    from quant_system.runtime_config import is_crypto_venue

    eff_venue = str(venue or (rt_cfg.venue if is_crypto_venue(rt_cfg.venue) else "binance")).strip().lower()
    if not is_crypto_venue(eff_venue):
        eff_venue = "binance"

    target_save: Path | None = (
        crypto_scan_path(eff_venue, mode) if save_path == _DEFAULT_SAVE_SENTINEL else save_path
    )

    if adapter is not None:
        ex_adapter = adapter
        profile = ex_adapter.profile
        fclient: Any = ex_adapter
        oclient: Any = ex_adapter
    elif futures_client is not None or options_client is not None:
        profile = get_exchange_profile(eff_venue)
        fclient = futures_client or BinanceFuturesClient.from_runtime(secrets_path=secrets_path, timeout=float(rt_cfg.api_timeout_seconds))
        oclient = options_client or BinanceOptionsAndAlphaClient(timeout=float(rt_cfg.api_timeout_seconds))
    else:
        ex_adapter = get_omni_adapter(eff_venue, secrets_path=secrets_path, timeout=float(rt_cfg.api_timeout_seconds))
        profile = ex_adapter.profile
        fclient = ex_adapter
        oclient = ex_adapter

    if mode == "binance_alpha":
        if not profile.supports_alpha_pool and options_client is None:
            out = {
                "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                "pool_mode": mode,
                "venue": eff_venue,
                "venue_display_name": profile.display_name,
                "exchange_profile": profile.to_dict(),
                "llm_used": False,
                "zero_lookahead": True,
                "supported": False,
                "notice": f"{profile.display_name} 暂不提供链上 Alpha 观察池，请切换至标准永续合约池。",
                "market_stats": {"alpha_count": 0, "leverage_allowed": False},
                "rows": [],
            }
            if target_save is not None:
                atomic_write_json(target_save, out)
            return out
        alpha_rows = oclient.alpha_hot_tokens(limit=max(1, min(25, int(limit))))
        out = {
            "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "pool_mode": mode,
            "venue": eff_venue,
            "venue_display_name": profile.display_name,
            "exchange_profile": profile.to_dict(),
            "llm_used": False,
            "zero_lookahead": True,
            "supported": True,
            "market_stats": {"alpha_count": len(alpha_rows), "leverage_allowed": False},
            "rows": alpha_rows,
            "tradfi_available_count": 0,
            "crypto_available_count": 0,
        }
        if target_save is not None:
            atomic_write_json(target_save, out)
        return out

    if mode == "tradfi_perps" and (not profile.supports_tradfi_perps) and futures_client is None:
        out = {
            "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "pool_mode": mode,
            "venue": eff_venue,
            "venue_display_name": profile.display_name,
            "exchange_profile": profile.to_dict(),
            "llm_used": False,
            "zero_lookahead": True,
            "supported": False,
            "notice": f"{profile.display_name} 公开永续 API 当前未开放直连美股永续映射合约；如需交易 209 个美股/商品永续请切换至 Binance。",
            "market_stats": {"total_active_contracts": 0, "crypto_perps_count": 0, "tradfi_equity_perps_count": 0, "commodity_perps_count": 0},
            "rows": [],
        }
        if target_save is not None:
            atomic_write_json(target_save, out)
        return out

    # 读取当前交易所全量元数据 + 资金费率 + 24h 行情（若 Binance fapi 返回 HTTP 451 地域限制，自动切至免 451 公共永续镜像）
    fallback_notice = ""
    effective_feed_venue = eff_venue
    try:
        ex_info = fclient.exchange_info()
        prem_map = fclient.premium_index()
        tik_map = fclient.ticker_24hr()
    except Exception as primary_err:  # noqa: BLE001
        err_low = str(primary_err).lower()
        is_geo_451 = ("451" in err_low) or ("restricted location" in err_low) or ("eligibility" in err_low)
        if not (is_geo_451 and eff_venue == "binance" and adapter is None and futures_client is None):
            raise
        recovered = False
        last_fb_err: Exception | None = None
        for fb_venue in ("okx", "bybit"):
            try:
                fb_adapter = get_omni_adapter(fb_venue, secrets_path=secrets_path, timeout=float(rt_cfg.api_timeout_seconds))
                ex_info = fb_adapter.exchange_info()
                prem_map = fb_adapter.premium_index()
                tik_map = fb_adapter.ticker_24hr()
                fclient = fb_adapter
                oclient = fb_adapter if getattr(fb_adapter.profile, "supports_options", False) else None
                effective_feed_venue = fb_venue
                fallback_notice = f"Binance fapi 地区受限 (HTTP 451)，已自动切换至 {fb_adapter.profile.display_name} 免限制公共永续通道完成扫描"
                recovered = True
                break
            except Exception as fb_err:  # noqa: BLE001
                last_fb_err = fb_err
        if not recovered:
            # 最终只读兜底：币安官方全球免 451 镜像 data-api.binance.vision
            import urllib.parse as _uparse
            import urllib.request as _ureq

            from quant_system.security.host_sentinel import HostSecuritySentinel
            from quant_system.venues.base import open_url_live

            _vision_ssl_ctx = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)

            def _vision_json(path: str) -> Any:
                req = _ureq.Request(
                    f"https://data-api.binance.vision{path}",
                    headers={"User-Agent": "PrismQuant-Scanner/1.0", "Accept": "application/json"},
                )
                with open_url_live(req, timeout=float(rt_cfg.api_timeout_seconds), ssl_context=_vision_ssl_ctx) as resp:
                    return json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))

            try:
                raw_t = _vision_json("/api/v3/ticker/24hr")
                tik_map = {}
                prem_map = {}
                active_syms: dict[str, Any] = {}
                for item in (raw_t if isinstance(raw_t, list) else []):
                    s = str(item.get("symbol") or "").upper()
                    if not s.endswith("USDT"):
                        continue
                    lp = float(item.get("lastPrice") or 0.0)
                    if lp <= 0:
                        continue
                    tik_map[s] = {
                        "last_price": lp,
                        "price_change_pct": float(item.get("priceChangePercent") or 0.0),
                        "quote_volume_usd": float(item.get("quoteVolume") or 0.0),
                    }
                    prem_map[s] = {
                        "mark_price": lp,
                        "basis_bps": 0.0,
                        "last_funding_pct": 0.0,
                        "annualized_funding_pct": 0.0,
                    }
                    active_syms[s] = {"underlying_type": "COIN"}
                ex_info = {"symbols": active_syms, "counts_by_type": {"COIN": len(active_syms)}}

                class _VisionFallbackClient:
                    def open_interest_change(self, symbol: str, period: str = "15m", limit: int = 8) -> dict[str, Any]:
                        return {"oi_change_pct": 0.0}

                    def taker_long_short_ratio(self, symbol: str, period: str = "15m", limit: int = 4) -> dict[str, Any]:
                        return {"window_ratio": 1.0}

                    def klines(self, symbol: str, interval: str = "1h", limit: int = 72, closed_only: bool = True) -> list[Any]:
                        from types import SimpleNamespace

                        qs = _uparse.urlencode({"symbol": str(symbol), "interval": str(interval), "limit": int(limit)})
                        arr = _vision_json(f"/api/v3/klines?{qs}")
                        rows_k = arr[:-1] if (closed_only and isinstance(arr, list) and len(arr) > 1) else (arr if isinstance(arr, list) else [])
                        return [
                            SimpleNamespace(
                                open=float(k[1]), high=float(k[2]), low=float(k[3]), close=float(k[4]), volume=float(k[5])
                            )
                            for k in rows_k
                            if isinstance(k, list) and len(k) >= 6
                        ]

                fclient = _VisionFallbackClient()
                oclient = None
                effective_feed_venue = "binance_vision"
                fallback_notice = "Binance fapi 地区受限 (HTTP 451)，已自动切换至 data-api.binance.vision 全球公共行情镜像完成扫描"
            except Exception:  # noqa: BLE001
                raise (last_fb_err or primary_err) from primary_err
    active_meta = ex_info.get("symbols") or {}

    if mode == "tradfi_perps":
        configured = [s.upper() for s in (rt_cfg.tradfi_perp_universe or DEFAULT_TRADFI_PERP_UNIVERSE)]
        dynamic_eq = [
            s
            for s, meta in active_meta.items()
            if meta.get("underlying_type") in {"EQUITY", "COMMODITY", "INDEX", "PREMARKET"}
        ]
        dynamic_eq.sort(key=lambda s: -float((tik_map.get(s) or {}).get("quote_volume_usd") or 0.0))
        wanted: list[str] = []
        for s in configured + dynamic_eq:
            if s in active_meta and s not in wanted:
                wanted.append(s)
            if len(wanted) >= max(4, min(20, int(limit))):
                break
    else:
        wanted = []
        for s in list(rt_cfg.crypto_universe or DEFAULT_CRYPTO_UNIVERSE):
            su = str(s).upper()
            if not active_meta or su in active_meta:
                wanted.append(su)
            if len(wanted) >= max(4, min(20, int(limit))):
                break

    opt_cache: dict[str, dict[str, Any]] = {}
    if (
        oclient is not None
        and getattr(getattr(oclient, "profile", profile), "supports_options", False)
        and any(s in _OPTION_UNDERLYINGS for s in wanted)
    ):
        for u in ("BTCUSDT", "ETHUSDT", "XAUUSDT"):
            if u in wanted or u == "BTCUSDT":
                try:
                    iv_res = oclient.options_iv_summary(u)
                    if iv_res:
                        opt_cache[u] = iv_res
                except Exception:  # noqa: BLE001
                    pass

    scored_rows: list[dict[str, Any]] = []
    for sym in wanted:
        prem = prem_map.get(sym) or {"mark_price": 0.0, "basis_bps": 0.0, "last_funding_pct": 0.0, "annualized_funding_pct": 0.0}
        tik = tik_map.get(sym) or {"last_price": prem.get("mark_price", 0.0), "price_change_pct": 0.0, "quote_volume_usd": 0.0}
        oi = fclient.open_interest_change(sym, period="15m", limit=8)
        taker = fclient.taker_long_short_ratio(sym, period="15m", limit=4)
        try:
            bars = fclient.klines(sym, interval="1h", limit=72, closed_only=True)
        except Exception:  # noqa: BLE001
            bars = []
        tech = _compute_technical_trend_metrics(
            [b.close for b in bars],
            [b.high for b in bars],
            [b.low for b in bars],
        )
        utype = str((active_meta.get(sym) or {}).get("underlying_type") or ("EQUITY" if mode == "tradfi_perps" else "COIN"))
        opt_iv = opt_cache.get(sym) or (opt_cache.get("BTCUSDT") if utype == "COIN" else None)
        scored_rows.append(
            _score_futures_row(
                symbol=sym,
                underlying_type=utype,
                prem=prem,
                tik=tik,
                oi=oi,
                taker=taker,
                tech=tech,
                opt_iv=opt_iv,
            )
        )

    scored_rows.sort(key=lambda r: (-abs(r["direction_score"]), -r["conviction"], r["symbol"]))

    llm_used = False
    if use_llm and scored_rows:
        overlay = _fetch_llm_crypto_overlay(
            scored_rows,
            runtime_config_path=runtime_config_path,
            secrets_path=secrets_path,
        )
        if overlay:
            llm_used = True
            for row in scored_rows:
                ov = overlay.get(row["symbol"])
                if isinstance(ov, dict):
                    raw_adj = ov.get("bias_score", 0.0)
                    adj_val = float(raw_adj) if isinstance(raw_adj, (int, float)) and math.isfinite(float(raw_adj)) else 0.0
                    adj = max(-15.0, min(15.0, adj_val))
                    row["direction_score"] = round(max(-100.0, min(100.0, row["direction_score"] + adj)), 1)
                    row["conviction"] = round(min(100.0, abs(row["direction_score"]) * 1.15), 1)
                    row["llm_light"] = str(ov.get("light") or "GREEN").upper()
                    note = str(ov.get("note") or "").strip()
                    if note:
                        row["rationale"] = f"{row['rationale']} · AI:{note}"
                    if row["llm_light"] == "RED":
                        row["signal"] = "VETO"
                    elif row["signal"] != "CARRY_ARB":
                        if row["direction_score"] >= 22.0:
                            row["signal"] = "LONG"
                        elif row["direction_score"] <= -22.0:
                            row["signal"] = "SHORT"
                        else:
                            row["signal"] = "HOLD"
            scored_rows.sort(key=lambda r: (-abs(r["direction_score"]), -r["conviction"], r["symbol"]))

    counts = ex_info.get("counts_by_type") or {}
    out = {
        "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "pool_mode": mode,
        "venue": eff_venue,
        "effective_feed_venue": effective_feed_venue,
        "fallback_notice": fallback_notice,
        "venue_display_name": profile.display_name,
        "exchange_profile": profile.to_dict(),
        "supported": True,
        "llm_used": llm_used,
        "zero_lookahead": True,
        "btc_options_iv": opt_cache.get("BTCUSDT"),
        "market_stats": {
            "total_active_contracts": int(ex_info.get("total_active") or 0),
            "crypto_perps_count": int(counts.get("COIN", 0)),
            "tradfi_equity_perps_count": int(counts.get("EQUITY", 0)),
            "commodity_perps_count": int(counts.get("COMMODITY", 0)),
            "counts_by_type": counts,
        },
        "rows": scored_rows,
    }
    if target_save is not None:
        atomic_write_json(target_save, out)
    return out
