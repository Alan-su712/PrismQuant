"""用户运行期配置中心：多模型 LLM 预设、5 大券商/交易所通道预设与原子持久化。"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.io_utils import FileLock, atomic_write_json, finite_float, safe_read_json
from quant_system.paths import RUNTIME

DEFAULT_RUNTIME_CONFIG_PATH = RUNTIME / "user_config.json"

VALID_WORKSPACE_PARTITIONS: tuple[str, ...] = ("us_equity", "crypto_omni", "prediction")
VALID_CRYPTO_EXEC_MODES: tuple[str, ...] = ("spot", "usdm_futures", "carry_arb")
VALID_CRYPTO_SCAN_POOLS: tuple[str, ...] = ("crypto_major", "tradfi_perps", "binance_alpha")
VALID_CRYPTO_TRADE_SCOPES: tuple[str, ...] = ("crypto_major", "tradfi_perps", "both")
VALID_CRYPTO_LEVERAGE_MODES: tuple[str, ...] = ("auto", "fixed")
VALID_CRYPTO_SUB_TABS: tuple[str, ...] = ("derivatives", "tradfi_perps", "prediction")
VALID_CRYPTO_RISK_PROFILES: tuple[str, ...] = ("standard", "micro_challenge")

MICRO_CHALLENGE_UNIVERSE: tuple[str, ...] = (
    "SOLUSDT",
    "ETHUSDT",
    "SUIUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "BNBUSDT",
    "AVAXUSDT",
    "ADAUSDT",
)

DEFAULT_CRYPTO_UNIVERSE: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "SUIUSDT",
)

DEFAULT_TRADFI_PERP_UNIVERSE: tuple[str, ...] = (
    "NVDAUSDT",
    "TSLAUSDT",
    "AAPLUSDT",
    "SPYUSDT",
    "QQQUSDT",
    "MSTRUSDT",
    "COINUSDT",
    "XAUUSDT",
)

LLM_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "label": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/chat/completions",
        "default_model": "deepseek-flash",
        "recommended_models": [
            "deepseek-flash",
            "deepseek-v4-pro",
        ],
        "secret_name": "deepseek_api_key",
        "env_var": "DEEPSEEK_API_KEY",
        "input_usd_per_m": 0.30,
        "output_usd_per_m": 1.20,
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1/chat/completions",
        "default_model": "gpt-6-luna",
        "recommended_models": [
            "gpt-6-luna",
            "gpt-6.1-terra",
            "gpt-6.2-sol",
            "gpt-6.2-astra",
        ],
        "secret_name": "openai_api_key",
        "env_var": "OPENAI_API_KEY",
        "input_usd_per_m": 0.10,
        "output_usd_per_m": 0.50,
        "requires_key": True,
    },
    "openrouter": {
        "label": "OpenRouter (Claude/GPT聚合)",
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "anthropic/claude-haiku-5.5",
        "recommended_models": [
            "anthropic/claude-haiku-5.5",
            "anthropic/claude-sonnet-5.5",
            "anthropic/claude-fable-5.2",
            "anthropic/claude-opus-5.5",
            "openai/gpt-6.2-astra",
        ],
        "secret_name": "openrouter_api_key",
        "env_var": "OPENROUTER_API_KEY",
        "input_usd_per_m": 0.80,
        "output_usd_per_m": 4.00,
        "requires_key": True,
    },
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "default_model": "gemini-3.8-flash",
        "recommended_models": [
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
            "gemini-4-hydrogen",
            "gemini-4-neon",
        ],
        "secret_name": "gemini_api_key",
        "env_var": "GEMINI_API_KEY",
        "input_usd_per_m": 0.15,
        "output_usd_per_m": 0.60,
        "requires_key": True,
    },
    "qwen": {
        "label": "阿里通义千问 (百炼)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "default_model": "qwen3.8-flash",
        "recommended_models": [
            "qwen3.8-flash",
            "qwen3.7-plus",
            "qwen3.8-max",
            "qwen4-max",
        ],
        "secret_name": "qwen_api_key",
        "env_var": "DASHSCOPE_API_KEY",
        "input_usd_per_m": 0.12,
        "output_usd_per_m": 0.36,
        "requires_key": True,
    },
    "siliconflow": {
        "label": "硅基流动 (SiliconFlow)",
        "base_url": "https://api.siliconflow.cn/v1/chat/completions",
        "default_model": "deepseek-ai/DeepSeek-V4.1-Flash",
        "recommended_models": [
            "deepseek-ai/DeepSeek-V4.1-Flash",
            "deepseek-ai/DeepSeek-V4-Pro",
            "Qwen/Qwen3.8-27B",
        ],
        "secret_name": "siliconflow_api_key",
        "env_var": "SILICONFLOW_API_KEY",
        "input_usd_per_m": 0.15,
        "output_usd_per_m": 0.60,
        "requires_key": True,
    },
    "ollama": {
        "label": "Ollama 本地离线模型 ($0)",
        "base_url": "http://127.0.0.1:11434/v1/chat/completions",
        "default_model": "qwen3.5:9b",
        "recommended_models": [
            "qwen3.5:9b",
            "qwen3.8:27b",
            "qwen3.6:27b",
        ],
        "secret_name": "",
        "env_var": "",
        "input_usd_per_m": 0.0,
        "output_usd_per_m": 0.0,
        "requires_key": False,
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "default_model": "",
        "recommended_models": [],
        "secret_name": "custom_llm_api_key",
        "env_var": "CUSTOM_LLM_API_KEY",
        "input_usd_per_m": 0.50,
        "output_usd_per_m": 1.50,
        "requires_key": True,
    },
}

VENUE_PRESETS: dict[str, dict[str, Any]] = {
    "schwab": {
        "label": "Charles Schwab (嘉信理财 · 美股)",
        "market_track": "us_equity",
        "default_base_url": "",
        "supports_public_quotes_without_key": False,
        "session_24_7": False,
        "spot_only": True,
        "secret_fields": [
            {"key": "schwab_client_id", "env": "SCHWAB_CLIENT_ID", "label": "App Key / Client ID"},
            {"key": "schwab_client_secret", "env": "SCHWAB_CLIENT_SECRET", "label": "App Secret / Client Secret"},
        ],
    },
    "ibkr": {
        "label": "Interactive Brokers (盈透证券 · 美股)",
        "market_track": "us_equity",
        "default_base_url": "https://127.0.0.1:5000/v1/api",
        "supports_public_quotes_without_key": False,
        "session_24_7": False,
        "spot_only": True,
        "secret_fields": [
            {"key": "ibkr_account_id", "env": "IBKR_ACCOUNT_ID", "label": "Account ID (可选)"},
        ],
    },
    "binance": {
        "label": "Binance Spot (币安现货 · 加密)",
        "market_track": "crypto_spot",
        "default_base_url": "https://api.binance.com",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": True,
        "secret_fields": [
            {"key": "binance_api_key", "env": "BINANCE_API_KEY", "label": "API Key"},
            {"key": "binance_api_secret", "env": "BINANCE_API_SECRET", "label": "API Secret"},
        ],
    },
    "bybit": {
        "label": "Bybit Spot (Bybit 现货 · 加密)",
        "market_track": "crypto_spot",
        "default_base_url": "https://api.bybit.com",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": True,
        "secret_fields": [
            {"key": "bybit_api_key", "env": "BYBIT_API_KEY", "label": "API Key"},
            {"key": "bybit_api_secret", "env": "BYBIT_API_SECRET", "label": "API Secret"},
        ],
    },
    "okx": {
        "label": "OKX Spot (欧易现货币币 · 加密)",
        "market_track": "crypto_spot",
        "default_base_url": "https://www.okx.com",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": True,
        "secret_fields": [
            {"key": "okx_api_key", "env": "OKX_API_KEY", "label": "API Key"},
            {"key": "okx_api_secret", "env": "OKX_API_SECRET", "label": "API Secret"},
            {"key": "okx_api_passphrase", "env": "OKX_API_PASSPHRASE", "label": "API Passphrase"},
        ],
    },
    "alpaca": {
        "label": "Alpaca Markets (美股零佣金 API 券商)",
        "market_track": "us_equity",
        "default_base_url": "https://paper-api.alpaca.markets",
        "supports_public_quotes_without_key": False,
        "session_24_7": False,
        "spot_only": True,
        "secret_fields": [
            {"key": "alpaca_api_key", "env": "ALPACA_API_KEY", "label": "API Key ID"},
            {"key": "alpaca_api_secret", "env": "ALPACA_API_SECRET", "label": "API Secret Key"},
        ],
    },
    "tradier": {
        "label": "Tradier Brokerage (美股与期权原生 REST 券商)",
        "market_track": "us_equity",
        "default_base_url": "https://sandbox.tradier.com",
        "supports_public_quotes_without_key": False,
        "session_24_7": False,
        "spot_only": True,
        "secret_fields": [
            {"key": "tradier_access_token", "env": "TRADIER_ACCESS_TOKEN", "label": "Bearer Access Token"},
            {"key": "tradier_account_id", "env": "TRADIER_ACCOUNT_ID", "label": "Account ID (可选)"},
        ],
    },
    "bitget": {
        "label": "Bitget (现货 + USDT-M 永续 · 加密)",
        "market_track": "crypto_spot",
        "default_base_url": "https://api.bitget.com",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": False,
        "secret_fields": [
            {"key": "bitget_api_key", "env": "BITGET_API_KEY", "label": "API Key"},
            {"key": "bitget_api_secret", "env": "BITGET_API_SECRET", "label": "API Secret"},
            {"key": "bitget_api_passphrase", "env": "BITGET_API_PASSPHRASE", "label": "API Passphrase"},
        ],
    },
    "gateio": {
        "label": "Gate.io (现货 + USDT 永续 · 加密)",
        "market_track": "crypto_spot",
        "default_base_url": "https://api.gateio.ws",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": False,
        "secret_fields": [
            {"key": "gateio_api_key", "env": "GATEIO_API_KEY", "label": "API Key (v4)"},
            {"key": "gateio_api_secret", "env": "GATEIO_API_SECRET", "label": "API Secret (v4)"},
        ],
    },
    "kucoin": {
        "label": "KuCoin (库币现货 + Futures 永续 · 加密)",
        "market_track": "crypto_spot",
        "default_base_url": "https://api.kucoin.com",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": False,
        "secret_fields": [
            {"key": "kucoin_api_key", "env": "KUCOIN_API_KEY", "label": "API Key"},
            {"key": "kucoin_api_secret", "env": "KUCOIN_API_SECRET", "label": "API Secret"},
            {"key": "kucoin_api_passphrase", "env": "KUCOIN_API_PASSPHRASE", "label": "API Passphrase"},
        ],
    },
    "hyperliquid": {
        "label": "Hyperliquid DEX (链上永续 DEX · 零封锁)",
        "market_track": "crypto_spot",
        "default_base_url": "https://api.hyperliquid.xyz",
        "supports_public_quotes_without_key": True,
        "session_24_7": True,
        "spot_only": False,
        "secret_fields": [
            {"key": "hyperliquid_wallet_address", "env": "HYPERLIQUID_WALLET_ADDRESS", "label": "Wallet Address 0x... (只读查账 · 可选)"},
            {"key": "hyperliquid_private_key", "env": "HYPERLIQUID_PRIVATE_KEY", "label": "API Agent Private Key (实盘签名 · 可选)"},
        ],
    },
}

TRADFI_VENUE_IDS: frozenset[str] = frozenset(
    vid for vid, meta in VENUE_PRESETS.items() if meta.get("market_track") == "us_equity"
)
CRYPTO_VENUE_IDS: frozenset[str] = frozenset(
    vid for vid, meta in VENUE_PRESETS.items() if meta.get("market_track") == "crypto_spot"
)


def is_tradfi_venue(venue_id: str | None) -> bool:
    """判断给定渠道 ID 是否属于传统金融（美股）渠道。"""
    return str(venue_id or "").strip().lower() in TRADFI_VENUE_IDS


def is_crypto_venue(venue_id: str | None) -> bool:
    """判断给定渠道 ID 是否属于加密货币 CEX/DEX 渠道。"""
    return str(venue_id or "").strip().lower() in CRYPTO_VENUE_IDS

_SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{2,20}$")


def _clean_url(raw: Any, *, default: str = "") -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    if any(ch in text for ch in ("\r", "\n", "\x00", " ")):
        return default
    if not (text.startswith("http://") or text.startswith("https://")):
        return default
    return text.rstrip("/") if not text.endswith("/chat/completions") else text


def _clean_proxy_url(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if any(ch in text for ch in ("\r", "\n", "\x00", " ")):
        return ""
    if not text.startswith(("http://", "https://", "socks5://", "socks5h://")):
        return ""
    return text.rstrip("/")[:256]


def _clean_universe(
    raw: Any,
    *,
    fallback: tuple[str, ...] = DEFAULT_CRYPTO_UNIVERSE,
    strip_dash: bool = True,
) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return fallback
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        sym = str(item or "").strip().upper().replace("/", "")
        if strip_dash:
            sym = sym.replace("-", "")
        if sym and _SYMBOL_RE.match(sym) and sym not in seen:
            seen.add(sym)
            cleaned.append(sym)
    return tuple(cleaned) if cleaned else fallback


DEVELOPER_PARAM_SPECS: dict[str, dict[str, Any]] = {
    # LLM 模型网关超参
    "llm_temperature": {
        "group": "llm",
        "type": "float",
        "min": 0.0,
        "max": 1.0,
        "default": 0.1,
        "label": "采样温度 (Temperature)",
        "desc": "越低越稳定确定，风控 JSON 推荐 0.0~0.2",
    },
    "llm_max_tokens": {
        "group": "llm",
        "type": "int",
        "min": 128,
        "max": 4096,
        "default": 1024,
        "label": "单次最大输出 Tokens",
        "desc": "限制每次风险灯评估输出长度与单次预扣费用（思考模型建议 ≥ 1024）",
    },
    "llm_refresh_minutes": {
        "group": "llm",
        "type": "int",
        "min": 5,
        "max": 180,
        "default": 30,
        "label": "AI 刷新周期 (分钟)",
        "desc": "每隔多少分钟重新抓取新闻并评估风险灯",
    },
    "llm_max_age_minutes": {
        "group": "llm",
        "type": "int",
        "min": 15,
        "max": 360,
        "default": 60,
        "label": "AI 评估缓存有效期 (分钟)",
        "desc": "超过此时间未刷新成功则在强制模式下暂停开新仓",
    },
    "llm_cost_cap_usd": {
        "group": "llm",
        "type": "float",
        "min": 0.0,
        "max": 1000.0,
        "default": 10.0,
        "label": "AI 累计预算硬上限 (USD)",
        "desc": "原子账本累计消耗触顶即拒绝发起新调用",
    },
    # 实验数学流形与 Alpha 策略参数（仅模拟盘 paper 生效）
    "experimental_mode": {
        "group": "strategy",
        "type": "choice",
        "choices": ("csevo", "wdro", "sym_evo", "off"),
        "default": "csevo",
        "label": "实验数学流形模式 1.0",
        "desc": "csevo=三轨反事实自进化 | wdro=拓扑鲁棒凸优化 | sym_evo=纯符号遗传 | off=纯规则基线",
    },
    "calm_bull_leverage": {
        "group": "strategy",
        "type": "float",
        "min": 1.0,
        "max": 1.35,
        "default": 1.35,
        "label": "模拟顺风加速杠杆",
        "desc": "仅模拟盘低波牛市触发（实盘永久锁定 1.00×）",
    },
    "calm_bull_vix_max": {
        "group": "strategy",
        "type": "float",
        "min": 12.0,
        "max": 40.0,
        "default": 22.0,
        "label": "顺风 VIX 上限阈值",
        "desc": "VIX 高于此值自动回退至 1.0× 仓位",
    },
    "vix_backwardation_th": {
        "group": "strategy",
        "type": "float",
        "min": 0.95,
        "max": 1.35,
        "default": 1.06,
        "label": "波动率倒挂触发比值",
        "desc": "短期/长期 IV 比值超过此阈值触发恐慌缩容",
    },
    "vix_backwardation_mult": {
        "group": "strategy",
        "type": "float",
        "min": 0.30,
        "max": 1.00,
        "default": 0.78,
        "label": "波动率倒挂仓位系数",
        "desc": "触发倒挂时目标仓位乘数",
    },
    "hard_stop_min_pct": {
        "group": "strategy",
        "type": "float",
        "min": 0.02,
        "max": 0.15,
        "default": 0.045,
        "label": "ATR 紧止损下限",
        "desc": "低波动标的单笔最小止损幅度（小数，如 0.045 = 4.5%）",
    },
    "hard_stop_max_pct": {
        "group": "strategy",
        "type": "float",
        "min": 0.03,
        "max": 0.25,
        "default": 0.085,
        "label": "ATR 紧止损上限",
        "desc": "高波动标的单笔最大止损幅度（如 0.085 = 8.5%）",
    },
    "trail_activate_gain": {
        "group": "strategy",
        "type": "float",
        "min": 0.02,
        "max": 0.30,
        "default": 0.06,
        "label": "吊灯移动止盈触发浮盈",
        "desc": "浮盈达到该比例后启动追踪保本止盈",
    },
    "score_power": {
        "group": "strategy",
        "type": "float",
        "min": 0.5,
        "max": 4.0,
        "default": 2.0,
        "label": "强弱打分幂次 (ScorePower)",
        "desc": "龙头配权集中度幂次，越大越向第一强股倾斜",
    },
    "sym_evo_min_t_stat": {
        "group": "strategy",
        "type": "float",
        "min": 1.2,
        "max": 3.0,
        "default": 1.6,
        "label": "SE-SymEvo 育苗晋升 t-stat",
        "desc": "影子育苗基因晋升实战的样本外 t 统计量门槛",
    },
    "sym_evo_min_nursery_steps": {
        "group": "strategy",
        "type": "int",
        "min": 10,
        "max": 60,
        "default": 25,
        "label": "SE-SymEvo 育苗最小结算步数",
        "desc": "新变异公式在 0 权重影子舱中至少经历的结算步数",
    },
    "wdro_radius_scale": {
        "group": "strategy",
        "type": "float",
        "min": 0.5,
        "max": 2.0,
        "default": 1.0,
        "label": "WDRO 鲁棒分布球半径缩放",
        "desc": "越大对协方差估计误差越保守、仓位更均衡",
    },
    "hawkes_damping_strength": {
        "group": "strategy",
        "type": "float",
        "min": 0.0,
        "max": 1.5,
        "default": 1.0,
        "label": "Hawkes 尾部传染阻尼系数",
        "desc": "高临界度暴跌爆发时顺风杠杆的自动压制强度",
    },
    # 引擎与模拟盘风控微调参数（实盘永久锁定硬门禁）
    "max_positions": {
        "group": "risk",
        "type": "int",
        "min": 1,
        "max": 200,
        "default": 3,
        "label": "最大同时持仓槽位",
        "desc": "模拟盘最大并发持仓数量（1–200，机构宽基分散可设 20–50+）",
    },
    "max_position_pct": {
        "group": "risk",
        "type": "float",
        "min": 0.01,
        "max": 1.00,
        "default": 0.58,
        "label": "单标的仓位上限比例",
        "desc": "单只标的占账户净值最大比例（0.01–1.00，机构 50 股分散建议 0.02–0.03）",
    },
    "intraday_stop_loss_pct": {
        "group": "risk",
        "type": "float",
        "min": 0.02,
        "max": 0.20,
        "default": 0.085,
        "label": "盘中硬止损线",
        "desc": "相对均价回撤达到该比例立即优先平仓（不看 AI 红绿灯）",
    },
    "daily_loss_limit_pct": {
        "group": "risk",
        "type": "float",
        "min": 0.02,
        "max": 0.20,
        "default": 0.08,
        "label": "当日亏损停机线 (%)",
        "desc": "模拟盘单日回撤触发该比例后自动停止当日新开仓",
    },
    "max_orders_per_day": {
        "group": "risk",
        "type": "int",
        "min": 0,
        "max": 100000,
        "default": 0,
        "label": "每日最大委托笔数 (0=不限)",
        "desc": "0 表示不限制每日下单次数；如需自定义封顶请填入正整数",
    },
    "max_spread_bps": {
        "group": "risk",
        "type": "float",
        "min": 5.0,
        "max": 150.0,
        "default": 45.0,
        "label": "最大允许盘口点差 (bps)",
        "desc": "买卖价差超过此基点拦截开仓（防流动性黑洞）",
    },
    "limit_offset_bps": {
        "group": "risk",
        "type": "float",
        "min": 0.0,
        "max": 50.0,
        "default": 5.0,
        "label": "限价单让价偏移 (bps)",
        "desc": "买单相对卖一上浮 / 卖单相对买一下浮基点数",
    },
    "max_limit_deviation_pct": {
        "group": "risk",
        "type": "float",
        "min": 0.10,
        "max": 2.50,
        "default": 0.50,
        "label": "限价最大偏离中间价 (%)",
        "desc": "防错价胖手指拦截阈值",
    },
    "max_quote_age_s": {
        "group": "risk",
        "type": "int",
        "min": 5,
        "max": 120,
        "default": 45,
        "label": "报价最大允许延迟 (秒)",
        "desc": "超过此秒数的陈旧盘口报价将被风控拦截",
    },
    "stale_order_cancel_cycles": {
        "group": "risk",
        "type": "int",
        "min": 1,
        "max": 10,
        "default": 2,
        "label": "陈旧挂单自动撤单周期",
        "desc": "连续多少个循环未成交后自动撤单释放资金",
    },
    "order_tif": {
        "group": "risk",
        "type": "choice",
        "choices": ("day", "gtc"),
        "default": "day",
        "label": "委托有效期 (Time-In-Force)",
        "desc": "day=当日有效 | gtc=撤销前有效（仅模拟盘执行偏好）",
    },
    "paper_fee_bps": {
        "group": "risk",
        "type": "float",
        "min": 0.0,
        "max": 50.0,
        "default": 0.0,
        "label": "模拟盘单边手续费 (bps)",
        "desc": "美股通常 0 bps，加密现货默认 10 bps",
    },
    "paper_slippage_bps": {
        "group": "risk",
        "type": "float",
        "min": 0.0,
        "max": 50.0,
        "default": 0.0,
        "label": "模拟盘额外压力滑点 (bps)",
        "desc": "用于更严苛的前向摩擦测试",
    },
    "loop_seconds": {
        "group": "risk",
        "type": "int",
        "min": 10,
        "max": 600,
        "default": 60,
        "label": "引擎盯盘轮询周期 (秒)",
        "desc": "每轮采集盘口与信号评估的间隔秒数",
    },
    "extended_max_spread_bps": {
        "group": "risk",
        "type": "float",
        "min": 5.0,
        "max": 120.0,
        "soft_min": 15.0,
        "soft_max": 60.0,
        "default": 35.0,
        "label": "盘前/盘后最大点差上限 (bps)",
        "desc": "美股盘前 (04:00–09:30) 与盘后 (16:00–20:00 ET) 独立点差黑洞熔断阈值",
    },
    "overnight_max_spread_bps": {
        "group": "risk",
        "type": "float",
        "min": 10.0,
        "max": 150.0,
        "soft_min": 20.0,
        "soft_max": 80.0,
        "default": 50.0,
        "label": "夜盘最大点差上限 (bps)",
        "desc": "美股 23 小时夜盘 (21:00–04:00 ET) 独立点差黑洞熔断阈值",
    },
    "extended_position_scale": {
        "group": "risk",
        "type": "float",
        "min": 0.10,
        "max": 1.00,
        "soft_min": 0.40,
        "soft_max": 0.90,
        "default": 0.75,
        "label": "盘前/盘后新开仓仓位折减系数",
        "desc": "盘前/盘后薄流动性时段自动缩容比例，常规盘到来后平滑补齐至 100%",
    },
    "overnight_position_scale": {
        "group": "risk",
        "type": "float",
        "min": 0.10,
        "max": 1.00,
        "soft_min": 0.25,
        "soft_max": 0.75,
        "default": 0.50,
        "label": "夜盘新开仓仓位折减系数",
        "desc": "夜盘 (21:00–04:00 ET) 自动降仓防薄盘口扫穿，保护性止损平仓永不打折",
    },
    "extended_limit_offset_bps": {
        "group": "risk",
        "type": "float",
        "min": 0.0,
        "max": 25.0,
        "default": 2.0,
        "label": "扩展时段限价让价上限 (bps)",
        "desc": "非 RTH 时段限制买单主动让价幅度，避免追扫薄盘口",
    },
    "extended_auction_buffer_enabled": {
        "group": "risk",
        "type": "bool",
        "default": True,
        "label": "开/收盘竞价尖刺缓冲",
        "desc": "09:28–09:31 与收盘前后 1 分钟禁止开新仓避开瞬时点差尖刺（止损平仓仍放行）",
    },
    "extended_paper_extra_slip_bps": {
        "group": "risk",
        "type": "float",
        "min": 0.0,
        "max": 30.0,
        "default": 3.0,
        "label": "盘前/盘后模拟附加滑点 (bps)",
        "desc": "模拟盘在盘前/盘后撮合时叠加的真实薄盘口摩擦成本",
    },
    "overnight_paper_extra_slip_bps": {
        "group": "risk",
        "type": "float",
        "min": 0.0,
        "max": 50.0,
        "default": 6.0,
        "label": "夜盘模拟附加滑点 (bps)",
        "desc": "模拟盘在 23 小时夜盘撮合时叠加的真实薄盘口摩擦成本",
    },
    # ==================== Alpha-X 衍生品全参数自由覆盖组 (alpha_x) ====================
    "half_risk_r": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.2,
        "max": 5.0,
        "soft_min": 0.7,
        "soft_max": 1.8,
        "default": 1.10,
        "label": "减半风险触发盈亏比 (R)",
        "desc": "浮盈达到该 R 倍数时将止损收窄至 half_risk_stop_r（0=跳过阶段一）",
    },
    "half_risk_stop_r": {
        "group": "alpha_x",
        "type": "float",
        "min": -0.95,
        "max": 0.0,
        "soft_min": -0.65,
        "soft_max": -0.20,
        "default": -0.45,
        "label": "阶段一收窄后止损位 (R)",
        "desc": "触发 half_risk_r 后止损由 -1.0R 推至该 R 位，保留正常呼吸空间",
    },
    "breakeven_r": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.4,
        "max": 8.0,
        "soft_min": 1.0,
        "soft_max": 2.5,
        "default": 1.65,
        "label": "保本锁盈触发盈亏比 (R)",
        "desc": "浮盈达到该 R 倍数时触发阶段二保本锁盈止损",
    },
    "breakeven_lock_r": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.0,
        "max": 2.0,
        "soft_min": 0.05,
        "soft_max": 0.60,
        "default": 0.25,
        "label": "保本锁盈净锁定幅度 (R)",
        "desc": "保本触发后将止损推至 entry + breakeven_lock_r * R，覆盖手续费与滑点",
    },
    "partial_tp_r": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.8,
        "max": 12.0,
        "soft_min": 1.6,
        "soft_max": 4.0,
        "default": 2.20,
        "label": "阶梯部分止盈触发 (R)",
        "desc": "浮盈达到该 R 倍数时平掉部分仓位并开启 ATR 吊灯移动追踪",
    },
    "trailing_atr_mult": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.5,
        "max": 6.0,
        "soft_min": 1.2,
        "soft_max": 3.0,
        "default": 1.80,
        "label": "ATR 吊灯移动追踪倍数",
        "desc": "追踪止盈开启后的止损回撤宽容度（ATR 倍数）",
    },
    "stop_cooldown_seconds": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.0,
        "max": 86400.0,
        "soft_min": 1800.0,
        "soft_max": 21600.0,
        "default": 10800.0,
        "label": "同标的止损防双打冷却 (秒)",
        "desc": "触发硬止损/强平后同标的冷却时长（默认 3 小时 = 10800s，0=不冷却）",
    },
    "max_tradfi_slots": {
        "group": "alpha_x",
        "type": "int",
        "min": 0,
        "max": 10,
        "soft_min": 0,
        "soft_max": 2,
        "default": 1,
        "label": "混合模式传统映射最大槽位",
        "desc": "加密+传统联合模式下传统映射永续最大同时占槽数（0=不限或全留给加密）",
    },
    "tradfi_stale_hours": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.0,
        "max": 168.0,
        "soft_min": 4.0,
        "soft_max": 24.0,
        "default": 8.0,
        "label": "传统映射僵死持仓时间止损 (小时)",
        "desc": "0=关闭；超过该小时数仍未保本且滞留横盘自动平仓释放槽位",
    },
    "crypto_stale_hours": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.0,
        "max": 336.0,
        "soft_min": 8.0,
        "soft_max": 48.0,
        "default": 16.0,
        "label": "加密主流僵死持仓时间止损 (小时)",
        "desc": "0=关闭；超过该小时数仍未部分止盈且横盘滞留自动换仓",
    },
    "chop_ker_threshold": {
        "group": "alpha_x",
        "type": "float",
        "min": 0.0,
        "max": 0.80,
        "soft_min": 0.18,
        "soft_max": 0.40,
        "default": 0.28,
        "label": "震荡市效率比软门禁 (KER)",
        "desc": "加密池中位 15m KER 低于该阈值时自动收紧突破确信度门槛",
    },
    "chop_min_conviction": {
        "group": "alpha_x",
        "type": "float",
        "min": 40.0,
        "max": 98.0,
        "soft_min": 65.0,
        "soft_max": 85.0,
        "default": 72.0,
        "label": "震荡市突破最低确信度",
        "desc": "触发震荡软门禁时 SQUEEZE_BREAKOUT 所需最低确信度评分",
    },
    # ==================== CPU / GPU 软硬件协同节流阀组 (hardware) ====================
    "compute_backend": {
        "group": "hardware",
        "type": "choice",
        "choices": ("auto", "numpy", "numba", "cuda", "mps"),
        "default": "auto",
        "label": "数学算力后端",
        "desc": "auto=按可用显存与规模智能调度 | numpy/numba/cuda/mps=显式指定",
    },
    "max_cpu_ratio": {
        "group": "hardware",
        "type": "float",
        "min": 0.10,
        "max": 0.95,
        "soft_min": 0.25,
        "soft_max": 0.70,
        "default": 0.50,
        "label": "CPU 最大核数占用上限",
        "desc": "防止量化任务打满整机 CPU 拖卡前台（默认 50% 逻辑核）",
    },
    "max_cpu_threads": {
        "group": "hardware",
        "type": "int",
        "min": 0,
        "max": 256,
        "default": 0,
        "label": "显式 CPU 线程上限 (0=按比例)",
        "desc": "大于 0 时直接按指定线程数封顶 BLAS 与计算线程池",
    },
    "max_vram_fraction": {
        "group": "hardware",
        "type": "float",
        "min": 0.05,
        "max": 0.85,
        "soft_min": 0.15,
        "soft_max": 0.50,
        "default": 0.30,
        "label": "GPU 显存单任务占用上限",
        "desc": "单次 GPU 加速计算允许占用的总显存比例上限（默认 30%）",
    },
    "min_free_vram_mb": {
        "group": "hardware",
        "type": "int",
        "min": 256,
        "max": 32768,
        "soft_min": 1024,
        "soft_max": 4096,
        "default": 2048,
        "label": "GPU 强制保留空闲显存 (MB)",
        "desc": "当前空闲显存低于该值时（如 Ollama 占用）自动无感退回限核 CPU，杜绝 OOM",
    },
    "batch_cooldown_ms": {
        "group": "hardware",
        "type": "int",
        "min": 0,
        "max": 500,
        "default": 15,
        "label": "大批量计算占空比冷却 (ms)",
        "desc": "分块蒙特卡洛/回测每批间主动让出时间片，保持桌面丝滑",
    },
    # ==================== 全链路 WebSocket 韧性参数组 (network) ====================
    "ws_ping_interval_s": {
        "group": "network",
        "type": "float",
        "min": 3.0,
        "max": 60.0,
        "soft_min": 10.0,
        "soft_max": 25.0,
        "default": 15.0,
        "label": "WS 独立心跳 Ping 间隔 (秒)",
        "desc": "独立心跳线程定时发 Ping 保活并采样 RTT",
    },
    "ws_pong_timeout_s": {
        "group": "network",
        "type": "float",
        "min": 2.0,
        "max": 45.0,
        "soft_min": 5.0,
        "soft_max": 20.0,
        "default": 10.0,
        "label": "WS Pong 超时强制断链阈值 (秒)",
        "desc": "发出 Ping 后超过该时长未收到 Pong 立即掐断半开僵尸连接并重连",
    },
    "ws_backoff_base_s": {
        "group": "network",
        "type": "float",
        "min": 0.2,
        "max": 10.0,
        "default": 1.0,
        "label": "WS 指数退避基础间隔 (秒)",
        "desc": "闪断重连第 1 次尝试的基础退避基准",
    },
    "ws_backoff_max_s": {
        "group": "network",
        "type": "float",
        "min": 2.0,
        "max": 120.0,
        "default": 30.0,
        "label": "WS 指数退避上限 (秒)",
        "desc": "连续断网时重连等待的最大封顶间隔",
    },
    "ws_jitter_mode": {
        "group": "network",
        "type": "choice",
        "choices": ("full", "equal", "none"),
        "default": "full",
        "label": "WS 重连随机抖动策略",
        "desc": "full=全随机抖动（最防惊群）| equal=半随机抖动 | none=确定性指数退避",
    },
    "ws_stable_reset_s": {
        "group": "network",
        "type": "float",
        "min": 5.0,
        "max": 300.0,
        "default": 30.0,
        "label": "WS 退避清零所需稳定在线时长 (秒)",
        "desc": "连接连续存活超过该时长后才重置退避阶梯，防止秒断雪崩",
    },
}


def _sanitize_override_dict(raw: Any, group: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        spec = DEVELOPER_PARAM_SPECS.get(str(k))
        if spec is None or spec["group"] != group or v is None or v == "":
            continue
        ptype = spec["type"]
        if ptype == "choice":
            s = str(v).strip().lower()
            if s in spec["choices"]:
                out[k] = s
        elif ptype == "int":
            f = finite_float(v)
            if f is not None:
                out[k] = int(round(min(spec["max"], max(spec["min"], f))))
        elif ptype == "float":
            f = finite_float(v)
            if f is not None:
                out[k] = round(min(float(spec["max"]), max(float(spec["min"]), f)), 4)
    return out


def resolve_param_group(rt_cfg: UserRuntimeConfig | None, group: str) -> dict[str, Any]:
    """按声明式 Schema 合并默认值与用户显式覆盖（零硬编码教条）。"""
    resolved: dict[str, Any] = {}
    for key, spec in DEVELOPER_PARAM_SPECS.items():
        if spec["group"] == group:
            resolved[key] = spec["default"]
    if rt_cfg is None:
        return resolved
    # 兼容老字段同步到 alpha_x 默认基线
    if group == "alpha_x":
        if getattr(rt_cfg, "crypto_breakeven_r", None) is not None:
            resolved["breakeven_r"] = float(rt_cfg.crypto_breakeven_r)
        if getattr(rt_cfg, "crypto_trailing_atr_mult", None) is not None:
            resolved["trailing_atr_mult"] = float(rt_cfg.crypto_trailing_atr_mult)
    attr_map = {
        "strategy": "strategy_overrides",
        "risk": "risk_overrides",
        "alpha_x": "alpha_x_overrides",
        "hardware": "hardware_overrides",
        "network": "network_overrides",
    }
    raw_ov = getattr(rt_cfg, attr_map.get(group, ""), None)
    if isinstance(raw_ov, dict):
        resolved.update(_sanitize_override_dict(raw_ov, group))
    return resolved


def collect_param_soft_warnings(rt_cfg: UserRuntimeConfig | None) -> list[dict[str, Any]]:
    """检查用户自主覆盖的参数是否超出推荐安全区间（仅提醒、不教条阻断）。"""
    if rt_cfg is None:
        return []
    warnings_out: list[dict[str, Any]] = []
    for group in ("strategy", "risk", "alpha_x", "hardware", "network"):
        eff = resolve_param_group(rt_cfg, group)
        for key, val in eff.items():
            spec = DEVELOPER_PARAM_SPECS.get(key)
            if not spec or not isinstance(val, (int, float)):
                continue
            smin = spec.get("soft_min")
            smax = spec.get("soft_max")
            if (smin is not None and val < float(smin)) or (smax is not None and val > float(smax)):
                warnings_out.append({
                    "group": group,
                    "key": key,
                    "value": val,
                    "soft_min": smin,
                    "soft_max": smax,
                    "label": spec.get("label", key),
                })
    return warnings_out


ALLOWED_WEBHOOK_EVENTS: tuple[str, ...] = (
    "fill",
    "stop_loss",
    "risk_reject",
    "crash",
    "daily_summary",
)

VALID_TRADFI_KLINE_SOURCES: frozenset[str] = frozenset(
    {"auto", "schwab", "ibkr", "alpaca", "tradier", "yahoo", "twelvedata", "polygon", "custom"}
)
VALID_CRYPTO_KLINE_SOURCES: frozenset[str] = frozenset(
    {"auto", "binance_futures", "binance_vision", "bybit", "okx", "bitget", "gateio", "kucoin", "hyperliquid", "custom"}
)
VALID_CUSTOM_KLINE_FORMATS: frozenset[str] = frozenset(
    {"auto", "ohlcv_json", "binance_array", "tv_udf"}
)


def _clean_kline_template_url(raw: object) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if not (txt.startswith("https://") or txt.startswith("http://")):
        return ""
    return txt[:512]


def _clean_auth_header_name(raw: object, default: str = "Authorization") -> str:
    txt = str(raw or "").strip()
    if not txt:
        return default
    # 允许 "query:apikey" 或常见 HTTP 请求头字符
    cleaned = "".join(ch for ch in txt if ch.isalnum() or ch in "-_:")
    return cleaned[:48] or default


SUPPORTED_LANGUAGES: tuple[str, ...] = ("zh-CN", "zh-TW", "en", "ja", "ko", "de", "fr", "es")


@dataclass
class UserRuntimeConfig:
    """用户可视化与开发者命令行共用的运行期配置。"""

    ui_mode: str = "dev"  # "dev" | "beginner"
    language: str = "en"  # Web UI default English: en | zh-CN | zh-TW | ja | ko | de | fr | es
    cli_language: str = "en"  # Developer CLI default English: en | zh-CN | zh-TW | ja | ko | de | fr | es
    theme_pref: str = "light"  # "light" | "dark" | "system"
    dashboard_poll_seconds: int = 5
    display_timezone: str = "Asia/Shanghai"  # "Asia/Shanghai" | "America/New_York" | "UTC"
    compact_tables: bool = False

    llm_provider: str = "deepseek"
    llm_model: str = ""
    llm_base_url: str = ""
    llm_enabled: bool = True
    llm_cost_cap_usd: float = 10.0
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1024
    llm_refresh_minutes: int = 30
    llm_max_age_minutes: int = 60
    llm_timeout_seconds: int = 30
    llm_news_lookback_hours: int = 48
    llm_json_fallback: bool = True

    market_track: str = "us_equity"
    venue: str = ""
    us_session_mode: str = "23h"  # "23h" | "extended" | "regular"
    strategy_mode: str = "core_index"
    crypto_strategy_mode: str = "pure_math_cta"
    benchmark_symbol: str = "QQQ"
    paper_capital_usd: float = 10_000.0
    crypto_universe: tuple[str, ...] = field(default_factory=lambda: DEFAULT_CRYPTO_UNIVERSE)
    us_custom_universe: tuple[str, ...] = ()
    dynamic_universe_enabled: bool = True
    strategy_overrides: dict[str, Any] = field(default_factory=dict)
    risk_overrides: dict[str, Any] = field(default_factory=dict)
    alpha_x_overrides: dict[str, Any] = field(default_factory=dict)
    hardware_overrides: dict[str, Any] = field(default_factory=dict)
    network_overrides: dict[str, Any] = field(default_factory=dict)
    plugin_overrides: dict[str, Any] = field(default_factory=dict)
    allow_expert_override: bool = False

    webhook_enabled: bool = False
    webhook_events: tuple[str, ...] = ("fill", "stop_loss", "crash")
    log_level: str = "INFO"
    journal_retention_days: int = 180

    # 独立开发者底层设置（本地服务、网络代理、空跑调试与追踪）
    dashboard_port: int = 8770
    http_proxy_url: str = ""
    api_timeout_seconds: int = 15
    api_max_retries: int = 3
    dry_run_orders: bool = False
    debug_trace_payloads: bool = False

    # V5 实验功能实验室独立开关（只读遥测/模拟盘可选联动，绝不削弱实盘硬门禁）
    exp_black_swan_enabled: bool = True
    exp_gex_rnd_enabled: bool = True
    exp_ic_debate_enabled: bool = False
    exp_rmt_fisher_rao_enabled: bool = True

    ibkr_gateway_url: str = "https://127.0.0.1:5000/v1/api"
    ibkr_verify_ssl: bool = False
    ibkr_account_id: str = ""
    venue_base_url: str = ""

    # 双市场 K 线数据源选择与自定义 HTTP JSON 端点接入
    tradfi_kline_source: str = "auto"  # "auto" | "schwab" | "ibkr" | "yahoo" | "twelvedata" | "polygon" | "custom"
    crypto_kline_source: str = "auto"  # "auto" | "binance_futures" | "binance_vision" | "bybit" | "okx" | "custom"
    kline_fallback_enabled: bool = True
    tradfi_kline_custom_url: str = ""
    tradfi_kline_custom_format: str = "auto"  # "auto" | "ohlcv_json" | "binance_array" | "tv_udf"
    tradfi_kline_custom_auth_header: str = "Authorization"
    crypto_kline_custom_url: str = ""
    crypto_kline_custom_format: str = "auto"
    crypto_kline_custom_auth_header: str = "Authorization"

    # 三大顶层业务分区 & 币安综合衍生品 / 预测市场风控参数
    workspace_partition: str = ""  # "us_equity" | "crypto_omni" | "prediction"
    crypto_exec_mode: str = "usdm_futures"  # "spot" | "usdm_futures" | "carry_arb"
    crypto_scan_pool: str = "crypto_major"  # "crypto_major" | "tradfi_perps" | "binance_alpha"
    crypto_trade_scope: str = "crypto_major"  # "crypto_major" | "tradfi_perps" | "both"
    crypto_leverage_mode: str = "auto"  # "auto" | "fixed"
    tradfi_perp_universe: tuple[str, ...] = field(default_factory=lambda: DEFAULT_TRADFI_PERP_UNIVERSE)
    futures_leverage: int = 3
    futures_allow_high_leverage_sandbox: bool = False
    futures_margin_mode: str = "ISOLATED"
    futures_max_risk_per_trade_pct: float = 1.5
    futures_live_capital_cap_usd: float = 100.0
    crypto_sub_tab: str = "derivatives"  # "derivatives" | "tradfi_perps" | "prediction"
    crypto_risk_profile: str = "standard"  # "standard" | "micro_challenge"
    crypto_paper_capital_usd: float = 10_000.0
    crypto_maker_only_entry: bool = True
    crypto_breakeven_r: float = 1.65
    crypto_trailing_atr_mult: float = 1.8
    crypto_live_max_dd_stop_pct: float = 20.0
    crypto_ws_fast_mode: bool = True
    crypto_reconcile_enabled: bool = False
    crypto_reconcile_interval_seconds: float = 30.0
    crypto_reconcile_kill_on_critical: bool = True
    crypto_private_ws_enabled: bool = False
    crypto_private_ws_stale_seconds: float = 60.0
    # 双保险实盘自动下单控制与全策略库实盘解锁
    execution_mode: str = "paper"  # "paper" | "live"
    live_auto_trade_enabled: bool = False
    live_unlock_all_strategies: bool = False
    live_tradfi_capital_cap_usd: float = 100.0
    prediction_paper_capital_usd: float = 1000.0
    prediction_min_edge_pct: float = 6.0
    prediction_kelly_fraction: float = 0.25
    prediction_horizon: str = "near_60d"  # "crypto_5m15m" | "binance" | "near_60d" | "all"
    prediction_auto_enabled: bool = False
    prediction_auto_interval_sec: int = 1
    prediction_auto_min_edge_pct: float = 5.0
    prediction_auto_max_open: int = 4
    prediction_early_tp_prob: float = 0.95
    prediction_daily_loss_cap_pct: float = 15.0
    prediction_max_stake_usd: float = 50.0
    prediction_require_clob_l2: bool = True
    prediction_strategy_profile: str = "sniper_85"  # "sniper_85" | "balanced"
    prediction_alpha_mode: str = "route_a_multi_alpha"  # "route_a_multi_alpha" | "legacy_5m_twap"
    prediction_allow_mid_sl: bool = False
    prediction_live_provider: str = "polymarket"  # "polymarket" | "binance_prediction"
    prediction_live_enabled: bool = False
    live_manual_acknowledged_at: str = ""
    observation_started_utc: str = ""
    observation_window_days: int = 14
    observation_note: str = ""

    # GitHub 项目实时更新检查与可选 Webhook 推送（完全由用户自主开关）
    github_update_enabled: bool = False
    github_update_notify: bool = True
    github_update_channel: str = "releases"  # "releases" | "commits"

    # 本地大脑 <-> 云端同机房 <5ms 执行节点配置（共享 HMAC 密钥存加密金库，绝不写进本文件）
    cloud_executor_enabled: bool = False
    cloud_executor_url: str = ""
    cloud_executor_region: str = "aws-tokyo"  # aws-tokyo | aws-singapore | aws-us-east | aws-frankfurt | custom
    github_update_repo: str = ""  # "owner/repo"；留空时尝试从本机 git origin 推断
    github_update_branch: str = "master"
    github_update_poll_minutes: int = 30
    github_webhook_enabled: bool = False

    updated_at: str = ""

    def __post_init__(self) -> None:
        mode = str(self.ui_mode or "dev").strip().lower()
        if mode == "pro":
            mode = "dev"
        self.ui_mode = mode if mode in {"dev", "beginner"} else "dev"

        lang = str(self.language or "en").strip()
        self.language = lang if lang in SUPPORTED_LANGUAGES else "en"

        cli_lang = str(self.cli_language or "en").strip()
        self.cli_language = cli_lang if cli_lang in SUPPORTED_LANGUAGES else "en"

        tpref = str(self.theme_pref or "light").strip().lower()
        self.theme_pref = tpref if tpref in {"light", "dark", "system"} else "light"

        poll = finite_float(self.dashboard_poll_seconds, default=5)
        self.dashboard_poll_seconds = int(round(min(60, max(2, poll if poll is not None else 5))))

        tz = str(self.display_timezone or "Asia/Shanghai").strip()
        self.display_timezone = tz if tz in {"Asia/Shanghai", "America/New_York", "UTC"} else "Asia/Shanghai"
        self.compact_tables = bool(self.compact_tables)

        provider = str(self.llm_provider or "deepseek").strip().lower()
        if provider not in LLM_PROVIDER_PRESETS:
            provider = "deepseek"
        self.llm_provider = provider
        preset = LLM_PROVIDER_PRESETS[provider]

        model = str(self.llm_model or "").strip()
        if not model and preset["default_model"]:
            model = str(preset["default_model"])
        self.llm_model = model[:128]
        self.llm_base_url = _clean_url(self.llm_base_url, default="")
        self.llm_enabled = bool(self.llm_enabled)

        cap = finite_float(self.llm_cost_cap_usd, default=10.0)
        self.llm_cost_cap_usd = round(min(1000.0, max(0.0, cap if cap is not None else 10.0)), 4)

        temp = finite_float(self.llm_temperature, default=0.1)
        self.llm_temperature = round(min(1.0, max(0.0, temp if temp is not None else 0.1)), 3)

        mtok = finite_float(self.llm_max_tokens, default=1024)
        self.llm_max_tokens = int(round(min(4096, max(128, mtok if mtok is not None else 1024))))

        ref_m = finite_float(self.llm_refresh_minutes, default=30)
        self.llm_refresh_minutes = int(round(min(180, max(5, ref_m if ref_m is not None else 30))))

        age_m = finite_float(self.llm_max_age_minutes, default=60)
        self.llm_max_age_minutes = int(round(min(360, max(max(15, self.llm_refresh_minutes), age_m if age_m is not None else 60))))

        to_s = finite_float(self.llm_timeout_seconds, default=30)
        self.llm_timeout_seconds = int(round(min(90, max(5, to_s if to_s is not None else 30))))

        nl_h = finite_float(self.llm_news_lookback_hours, default=48)
        self.llm_news_lookback_hours = int(round(min(168, max(6, nl_h if nl_h is not None else 48))))
        self.llm_json_fallback = bool(self.llm_json_fallback)

        raw_track = str(self.market_track or "").strip().lower()
        raw_venue = str(self.venue or "").strip().lower()
        if raw_venue in VENUE_PRESETS:
            self.venue = raw_venue
            self.market_track = str(VENUE_PRESETS[raw_venue]["market_track"])
        else:
            if raw_track == "crypto_spot":
                self.market_track = "crypto_spot"
                self.venue = "binance"
            else:
                self.market_track = "us_equity"
                self.venue = "schwab"

        strat = str(self.strategy_mode or "core_index").strip()
        self.strategy_mode = strat[:64] if strat else "core_index"

        from quant_system.calendar import normalize_us_session_mode

        self.us_session_mode = normalize_us_session_mode(self.us_session_mode, default="23h")

        bench = str(self.benchmark_symbol or "QQQ").strip().upper()
        self.benchmark_symbol = bench if bench in {"QQQ", "SPY", "BTCUSDT"} else "QQQ"

        paper_cap = finite_float(self.paper_capital_usd, default=10_000.0)
        self.paper_capital_usd = round(max(10.0, paper_cap if paper_cap is not None else 10_000.0), 2)

        self.crypto_universe = _clean_universe(self.crypto_universe, fallback=DEFAULT_CRYPTO_UNIVERSE, strip_dash=True)
        self.us_custom_universe = _clean_universe(self.us_custom_universe, fallback=(), strip_dash=False)
        self.dynamic_universe_enabled = bool(self.dynamic_universe_enabled)
        self.strategy_overrides = _sanitize_override_dict(self.strategy_overrides, "strategy")
        if (
            "hard_stop_min_pct" in self.strategy_overrides
            and "hard_stop_max_pct" in self.strategy_overrides
            and self.strategy_overrides["hard_stop_min_pct"] > self.strategy_overrides["hard_stop_max_pct"]
        ):
            self.strategy_overrides["hard_stop_max_pct"] = self.strategy_overrides["hard_stop_min_pct"]
        self.risk_overrides = _sanitize_override_dict(self.risk_overrides, "risk")
        self.alpha_x_overrides = _sanitize_override_dict(self.alpha_x_overrides, "alpha_x")
        self.hardware_overrides = _sanitize_override_dict(self.hardware_overrides, "hardware")
        self.network_overrides = _sanitize_override_dict(self.network_overrides, "network")
        self.plugin_overrides = dict(self.plugin_overrides) if isinstance(self.plugin_overrides, dict) else {}
        self.allow_expert_override = bool(self.allow_expert_override)

        self.webhook_enabled = bool(self.webhook_enabled)
        if isinstance(self.webhook_events, (list, tuple)):
            ev_clean = tuple(dict.fromkeys(str(e).strip().lower() for e in self.webhook_events if str(e).strip().lower() in ALLOWED_WEBHOOK_EVENTS))
            self.webhook_events = ev_clean
        else:
            self.webhook_events = ("fill", "stop_loss", "crash")

        llvl = str(self.log_level or "INFO").strip().upper()
        self.log_level = llvl if llvl in {"DEBUG", "INFO", "WARNING"} else "INFO"

        ret_d = finite_float(self.journal_retention_days, default=180)
        self.journal_retention_days = int(round(min(365, max(30, ret_d if ret_d is not None else 180))))

        dport = finite_float(self.dashboard_port, default=8770)
        self.dashboard_port = int(round(min(65535, max(1024, dport if dport is not None else 8770))))
        self.http_proxy_url = _clean_proxy_url(self.http_proxy_url)
        api_to = finite_float(self.api_timeout_seconds, default=15)
        self.api_timeout_seconds = int(round(min(120, max(5, api_to if api_to is not None else 15))))
        api_ret = finite_float(self.api_max_retries, default=3)
        self.api_max_retries = int(round(min(8, max(0, api_ret if api_ret is not None else 3))))
        self.dry_run_orders = bool(self.dry_run_orders)
        self.debug_trace_payloads = bool(self.debug_trace_payloads)
        self.exp_black_swan_enabled = bool(self.exp_black_swan_enabled)
        self.exp_gex_rnd_enabled = bool(self.exp_gex_rnd_enabled)
        self.exp_ic_debate_enabled = bool(self.exp_ic_debate_enabled)
        self.exp_rmt_fisher_rao_enabled = bool(self.exp_rmt_fisher_rao_enabled)

        self.ibkr_gateway_url = _clean_url(
            self.ibkr_gateway_url,
            default="https://127.0.0.1:5000/v1/api",
        )
        self.ibkr_verify_ssl = bool(self.ibkr_verify_ssl)
        self.ibkr_account_id = str(self.ibkr_account_id or "").strip()[:32]
        self.venue_base_url = _clean_url(self.venue_base_url, default="")

        tk_src = str(self.tradfi_kline_source or "auto").strip().lower()
        self.tradfi_kline_source = tk_src if tk_src in VALID_TRADFI_KLINE_SOURCES else "auto"
        ck_src = str(self.crypto_kline_source or "auto").strip().lower()
        self.crypto_kline_source = ck_src if ck_src in VALID_CRYPTO_KLINE_SOURCES else "auto"
        self.kline_fallback_enabled = bool(self.kline_fallback_enabled)
        self.tradfi_kline_custom_url = _clean_kline_template_url(self.tradfi_kline_custom_url)
        tfmt = str(self.tradfi_kline_custom_format or "auto").strip().lower()
        self.tradfi_kline_custom_format = tfmt if tfmt in VALID_CUSTOM_KLINE_FORMATS else "auto"
        self.tradfi_kline_custom_auth_header = _clean_auth_header_name(self.tradfi_kline_custom_auth_header)
        self.crypto_kline_custom_url = _clean_kline_template_url(self.crypto_kline_custom_url)
        cfmt = str(self.crypto_kline_custom_format or "auto").strip().lower()
        self.crypto_kline_custom_format = cfmt if cfmt in VALID_CUSTOM_KLINE_FORMATS else "auto"
        self.crypto_kline_custom_auth_header = _clean_auth_header_name(self.crypto_kline_custom_auth_header)

        part = str(self.workspace_partition or "").strip().lower()
        if part not in VALID_WORKSPACE_PARTITIONS:
            part = "crypto_omni" if is_crypto_venue(self.venue) else "us_equity"
        self.workspace_partition = part

        cmode = str(self.crypto_exec_mode or "usdm_futures").strip().lower()
        self.crypto_exec_mode = cmode if cmode in VALID_CRYPTO_EXEC_MODES else "usdm_futures"

        spool = str(self.crypto_scan_pool or "crypto_major").strip().lower()
        self.crypto_scan_pool = spool if spool in VALID_CRYPTO_SCAN_POOLS else "crypto_major"

        tscope = str(self.crypto_trade_scope or "crypto_major").strip().lower()
        self.crypto_trade_scope = tscope if tscope in VALID_CRYPTO_TRADE_SCOPES else "crypto_major"

        lmode = str(self.crypto_leverage_mode or "auto").strip().lower()
        self.crypto_leverage_mode = lmode if lmode in VALID_CRYPTO_LEVERAGE_MODES else "auto"

        self.tradfi_perp_universe = _clean_universe(
            self.tradfi_perp_universe,
            fallback=DEFAULT_TRADFI_PERP_UNIVERSE,
            strip_dash=True,
        )

        self.futures_allow_high_leverage_sandbox = bool(self.futures_allow_high_leverage_sandbox)
        # 默认逐仓保证金，避免全仓交叉传染
        self.futures_margin_mode = "ISOLATED"
        f_lev = finite_float(self.futures_leverage, default=3)
        max_lev = 125 if self.futures_allow_high_leverage_sandbox else 20
        self.futures_leverage = int(round(min(max_lev, max(1, f_lev if f_lev is not None else 3))))

        f_risk = finite_float(self.futures_max_risk_per_trade_pct, default=1.5)
        rprof = str(self.crypto_risk_profile or "standard").strip().lower()
        self.crypto_risk_profile = rprof if rprof in VALID_CRYPTO_RISK_PROFILES else "standard"
        self.futures_max_risk_per_trade_pct = round(min(100.0, max(0.1, f_risk if f_risk is not None else 1.5)), 2)

        f_cap = finite_float(self.futures_live_capital_cap_usd, default=100.0)
        self.futures_live_capital_cap_usd = round(max(1.0, f_cap if f_cap is not None else 100.0), 2)

        sub_tab = str(self.crypto_sub_tab or "derivatives").strip().lower()
        self.crypto_sub_tab = sub_tab if sub_tab in VALID_CRYPTO_SUB_TABS else "derivatives"

        cp_cap = finite_float(self.crypto_paper_capital_usd, default=10_000.0)
        self.crypto_paper_capital_usd = round(max(1.0, cp_cap if cp_cap is not None else 10_000.0), 2)
        self.crypto_maker_only_entry = bool(self.crypto_maker_only_entry)

        be_r = finite_float(self.crypto_breakeven_r, default=1.65)
        self.crypto_breakeven_r = round(min(10.0, max(0.3, be_r if be_r is not None else 1.65)), 2)

        tr_m = finite_float(self.crypto_trailing_atr_mult, default=1.8)
        self.crypto_trailing_atr_mult = round(min(10.0, max(0.5, tr_m if tr_m is not None else 1.8)), 2)

        dd_s = finite_float(self.crypto_live_max_dd_stop_pct, default=20.0)
        self.crypto_live_max_dd_stop_pct = round(min(100.0, max(1.0, dd_s if dd_s is not None else 20.0)), 1)
        self.crypto_ws_fast_mode = bool(self.crypto_ws_fast_mode)
        self.crypto_reconcile_enabled = bool(self.crypto_reconcile_enabled)
        rec_iv = finite_float(self.crypto_reconcile_interval_seconds, default=30.0)
        self.crypto_reconcile_interval_seconds = round(
            min(3600.0, max(5.0, rec_iv if rec_iv is not None else 30.0)), 1
        )
        self.crypto_reconcile_kill_on_critical = bool(self.crypto_reconcile_kill_on_critical)
        self.crypto_private_ws_enabled = bool(self.crypto_private_ws_enabled)
        pw_iv = finite_float(self.crypto_private_ws_stale_seconds, default=60.0)
        self.crypto_private_ws_stale_seconds = round(
            min(600.0, max(10.0, pw_iv if pw_iv is not None else 60.0)), 1
        )

        exec_m = str(self.execution_mode or "paper").strip().lower()
        self.execution_mode = exec_m if exec_m in {"paper", "live"} else "paper"
        self.live_auto_trade_enabled = bool(self.live_auto_trade_enabled) and (self.execution_mode == "live")
        self.live_unlock_all_strategies = bool(self.live_unlock_all_strategies)
        lt_cap = finite_float(self.live_tradfi_capital_cap_usd, default=100.0)
        self.live_tradfi_capital_cap_usd = round(max(1.0, lt_cap if lt_cap is not None else 100.0), 2)

        p_cap = finite_float(self.prediction_paper_capital_usd, default=1000.0)
        self.prediction_paper_capital_usd = round(max(1.0, p_cap if p_cap is not None else 1000.0), 2)

        p_edge = finite_float(self.prediction_min_edge_pct, default=6.0)
        self.prediction_min_edge_pct = round(min(50.0, max(0.5, p_edge if p_edge is not None else 6.0)), 2)

        p_kelly = finite_float(self.prediction_kelly_fraction, default=0.25)
        self.prediction_kelly_fraction = round(min(1.0, max(0.01, p_kelly if p_kelly is not None else 0.25)), 2)

        p_hor = str(self.prediction_horizon or "near_60d").strip().lower()
        self.prediction_horizon = (
            p_hor if p_hor in {"crypto_5m15m", "binance", "near_60d", "all"} else "near_60d"
        )

        self.prediction_auto_enabled = bool(self.prediction_auto_enabled)
        try:
            self.prediction_auto_interval_sec = max(1, min(300, int(self.prediction_auto_interval_sec)))
        except (TypeError, ValueError):
            self.prediction_auto_interval_sec = 1

        pa_edge = finite_float(self.prediction_auto_min_edge_pct, default=5.0)
        self.prediction_auto_min_edge_pct = round(min(50.0, max(0.5, pa_edge if pa_edge is not None else 5.0)), 2)

        try:
            self.prediction_auto_max_open = max(1, min(50, int(self.prediction_auto_max_open)))
        except (TypeError, ValueError):
            self.prediction_auto_max_open = 4

        pa_tp = finite_float(self.prediction_early_tp_prob, default=0.95)
        self.prediction_early_tp_prob = round(min(0.99, max(0.55, pa_tp if pa_tp is not None else 0.95)), 3)

        pa_loss = finite_float(self.prediction_daily_loss_cap_pct, default=15.0)
        self.prediction_daily_loss_cap_pct = round(min(100.0, max(1.0, pa_loss if pa_loss is not None else 15.0)), 2)
        pa_stake = finite_float(self.prediction_max_stake_usd, default=50.0)
        self.prediction_max_stake_usd = round(max(1.0, pa_stake if pa_stake is not None else 50.0), 2)
        self.prediction_require_clob_l2 = bool(self.prediction_require_clob_l2)
        p_prof = str(self.prediction_strategy_profile or "sniper_85").strip().lower()
        self.prediction_strategy_profile = p_prof if p_prof in {"sniper_85", "balanced"} else "sniper_85"
        p_alpha = str(self.prediction_alpha_mode or "route_a_multi_alpha").strip().lower()
        self.prediction_alpha_mode = (
            p_alpha if p_alpha in {"route_a_multi_alpha", "legacy_5m_twap"} else "route_a_multi_alpha"
        )
        self.prediction_allow_mid_sl = bool(self.prediction_allow_mid_sl)
        p_prov = str(self.prediction_live_provider or "polymarket").strip().lower()
        self.prediction_live_provider = p_prov if p_prov in {"polymarket", "binance_prediction"} else "polymarket"
        self.prediction_live_enabled = bool(self.prediction_live_enabled)
        self.live_manual_acknowledged_at = str(self.live_manual_acknowledged_at or "").strip()[:64]
        self.observation_started_utc = str(self.observation_started_utc or "").strip()[:64]
        try:
            self.observation_window_days = max(1, min(90, int(self.observation_window_days)))
        except (TypeError, ValueError):
            self.observation_window_days = 14
        self.observation_note = str(self.observation_note or "").strip()[:160]

        self.github_update_enabled = bool(self.github_update_enabled)
        self.github_update_notify = bool(self.github_update_notify)
        gh_ch = str(self.github_update_channel or "releases").strip().lower()
        self.github_update_channel = gh_ch if gh_ch in {"releases", "commits"} else "releases"
        gh_repo_raw = str(self.github_update_repo or "").strip()
        if gh_repo_raw:
            gh_repo_raw = re.sub(r"^https?://(?:www\.)?github\.com/", "", gh_repo_raw, flags=re.IGNORECASE)
            gh_repo_raw = re.sub(r"^git@github\.com:", "", gh_repo_raw, flags=re.IGNORECASE)
            gh_repo_raw = gh_repo_raw.removesuffix(".git").strip("/")
            m_repo = re.match(r"^([A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100})$", gh_repo_raw)
            self.github_update_repo = m_repo.group(1) if m_repo else ""
        else:
            self.github_update_repo = ""
        gh_br = re.sub(r"[^A-Za-z0-9_./-]", "", str(self.github_update_branch or "master").strip())[:64]
        self.github_update_branch = gh_br or "master"
        try:
            self.github_update_poll_minutes = max(5, min(1440, int(self.github_update_poll_minutes)))
        except (TypeError, ValueError):
            self.github_update_poll_minutes = 30
        self.github_webhook_enabled = bool(self.github_webhook_enabled)

        self.updated_at = str(self.updated_at or "").strip()[:64]

    def resolved_llm_base_url(self) -> str:
        if self.llm_base_url:
            return self.llm_base_url
        return str(LLM_PROVIDER_PRESETS[self.llm_provider]["base_url"])

    def resolved_llm_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        return str(LLM_PROVIDER_PRESETS[self.llm_provider]["default_model"])

    def llm_preset(self) -> dict[str, Any]:
        return deepcopy(LLM_PROVIDER_PRESETS[self.llm_provider])

    def venue_preset(self) -> dict[str, Any]:
        return deepcopy(VENUE_PRESETS[self.venue])

    @property
    def active_domain(self) -> str:
        """顶级业务域唯一事实来源：加密综合平台返回 'crypto'，传统美股券商返回 'tradfi'。"""
        return "crypto" if is_crypto_venue(self.venue) else "tradfi"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ui_mode": self.ui_mode,
            "language": self.language,
            "cli_language": self.cli_language,
            "theme_pref": self.theme_pref,
            "dashboard_poll_seconds": self.dashboard_poll_seconds,
            "display_timezone": self.display_timezone,
            "compact_tables": self.compact_tables,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "llm_enabled": self.llm_enabled,
            "llm_cost_cap_usd": self.llm_cost_cap_usd,
            "llm_temperature": self.llm_temperature,
            "llm_max_tokens": self.llm_max_tokens,
            "llm_refresh_minutes": self.llm_refresh_minutes,
            "llm_max_age_minutes": self.llm_max_age_minutes,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_news_lookback_hours": self.llm_news_lookback_hours,
            "llm_json_fallback": self.llm_json_fallback,
            "market_track": self.market_track,
            "venue": self.venue,
            "us_session_mode": self.us_session_mode,
            "strategy_mode": self.strategy_mode,
            "crypto_strategy_mode": self.crypto_strategy_mode,
            "benchmark_symbol": self.benchmark_symbol,
            "paper_capital_usd": self.paper_capital_usd,
            "crypto_universe": list(self.crypto_universe),
            "us_custom_universe": list(self.us_custom_universe),
            "dynamic_universe_enabled": self.dynamic_universe_enabled,
            "strategy_overrides": dict(self.strategy_overrides),
            "risk_overrides": dict(self.risk_overrides),
            "alpha_x_overrides": dict(self.alpha_x_overrides),
            "hardware_overrides": dict(self.hardware_overrides),
            "network_overrides": dict(self.network_overrides),
            "plugin_overrides": dict(self.plugin_overrides),
            "allow_expert_override": self.allow_expert_override,
            "webhook_enabled": self.webhook_enabled,
            "webhook_events": list(self.webhook_events),
            "log_level": self.log_level,
            "journal_retention_days": self.journal_retention_days,
            "dashboard_port": self.dashboard_port,
            "http_proxy_url": self.http_proxy_url,
            "api_timeout_seconds": self.api_timeout_seconds,
            "api_max_retries": self.api_max_retries,
            "dry_run_orders": self.dry_run_orders,
            "debug_trace_payloads": self.debug_trace_payloads,
            "exp_black_swan_enabled": self.exp_black_swan_enabled,
            "exp_gex_rnd_enabled": self.exp_gex_rnd_enabled,
            "exp_ic_debate_enabled": self.exp_ic_debate_enabled,
            "exp_rmt_fisher_rao_enabled": self.exp_rmt_fisher_rao_enabled,
            "ibkr_gateway_url": self.ibkr_gateway_url,
            "ibkr_verify_ssl": self.ibkr_verify_ssl,
            "ibkr_account_id": "",
            "venue_base_url": self.venue_base_url,
            "tradfi_kline_source": self.tradfi_kline_source,
            "crypto_kline_source": self.crypto_kline_source,
            "kline_fallback_enabled": self.kline_fallback_enabled,
            "tradfi_kline_custom_url": self.tradfi_kline_custom_url,
            "tradfi_kline_custom_format": self.tradfi_kline_custom_format,
            "tradfi_kline_custom_auth_header": self.tradfi_kline_custom_auth_header,
            "crypto_kline_custom_url": self.crypto_kline_custom_url,
            "crypto_kline_custom_format": self.crypto_kline_custom_format,
            "crypto_kline_custom_auth_header": self.crypto_kline_custom_auth_header,
            "workspace_partition": self.workspace_partition,
            "crypto_exec_mode": self.crypto_exec_mode,
            "crypto_scan_pool": self.crypto_scan_pool,
            "crypto_trade_scope": self.crypto_trade_scope,
            "crypto_leverage_mode": self.crypto_leverage_mode,
            "tradfi_perp_universe": list(self.tradfi_perp_universe),
            "futures_leverage": self.futures_leverage,
            "futures_allow_high_leverage_sandbox": self.futures_allow_high_leverage_sandbox,
            "futures_margin_mode": self.futures_margin_mode,
            "futures_max_risk_per_trade_pct": self.futures_max_risk_per_trade_pct,
            "futures_live_capital_cap_usd": self.futures_live_capital_cap_usd,
            "crypto_sub_tab": self.crypto_sub_tab,
            "crypto_risk_profile": self.crypto_risk_profile,
            "crypto_paper_capital_usd": self.crypto_paper_capital_usd,
            "crypto_maker_only_entry": self.crypto_maker_only_entry,
            "crypto_breakeven_r": self.crypto_breakeven_r,
            "crypto_trailing_atr_mult": self.crypto_trailing_atr_mult,
            "crypto_live_max_dd_stop_pct": self.crypto_live_max_dd_stop_pct,
            "crypto_ws_fast_mode": self.crypto_ws_fast_mode,
            "crypto_reconcile_enabled": self.crypto_reconcile_enabled,
            "crypto_reconcile_interval_seconds": self.crypto_reconcile_interval_seconds,
            "crypto_reconcile_kill_on_critical": self.crypto_reconcile_kill_on_critical,
            "crypto_private_ws_enabled": self.crypto_private_ws_enabled,
            "crypto_private_ws_stale_seconds": self.crypto_private_ws_stale_seconds,
            "execution_mode": self.execution_mode,
            "live_auto_trade_enabled": self.live_auto_trade_enabled,
            "live_unlock_all_strategies": self.live_unlock_all_strategies,
            "live_tradfi_capital_cap_usd": self.live_tradfi_capital_cap_usd,
            "prediction_paper_capital_usd": self.prediction_paper_capital_usd,
            "prediction_min_edge_pct": self.prediction_min_edge_pct,
            "prediction_kelly_fraction": self.prediction_kelly_fraction,
            "prediction_horizon": self.prediction_horizon,
            "prediction_auto_enabled": self.prediction_auto_enabled,
            "prediction_auto_interval_sec": self.prediction_auto_interval_sec,
            "prediction_auto_min_edge_pct": self.prediction_auto_min_edge_pct,
            "prediction_auto_max_open": self.prediction_auto_max_open,
            "prediction_early_tp_prob": self.prediction_early_tp_prob,
            "prediction_daily_loss_cap_pct": self.prediction_daily_loss_cap_pct,
            "prediction_max_stake_usd": self.prediction_max_stake_usd,
            "prediction_require_clob_l2": self.prediction_require_clob_l2,
            "prediction_strategy_profile": self.prediction_strategy_profile,
            "prediction_alpha_mode": self.prediction_alpha_mode,
            "prediction_allow_mid_sl": self.prediction_allow_mid_sl,
            "prediction_live_provider": self.prediction_live_provider,
            "prediction_live_enabled": self.prediction_live_enabled,
            "live_manual_acknowledged_at": self.live_manual_acknowledged_at,
            "observation_started_utc": self.observation_started_utc,
            "observation_window_days": self.observation_window_days,
            "observation_note": self.observation_note,
            "github_update_enabled": self.github_update_enabled,
            "cloud_executor_enabled": bool(self.cloud_executor_enabled),
            "cloud_executor_url": str(self.cloud_executor_url or "").strip(),
            "cloud_executor_region": str(self.cloud_executor_region or "aws-tokyo").strip(),
            "github_update_notify": self.github_update_notify,
            "github_update_channel": self.github_update_channel,
            "github_update_repo": self.github_update_repo,
            "github_update_branch": self.github_update_branch,
            "github_update_poll_minutes": self.github_update_poll_minutes,
            "github_webhook_enabled": self.github_webhook_enabled,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> UserRuntimeConfig:
        if not isinstance(raw, dict):
            return cls()
        provider = str(raw.get("llm_provider", "deepseek") or "deepseek").strip().lower()
        if provider not in LLM_PROVIDER_PRESETS:
            provider = "deepseek"
        venue_raw = str(raw.get("venue", "") or "").strip().lower()
        track_raw = str(raw.get("market_track", "us_equity") or "us_equity").strip().lower()

        def _b(val: object, default: bool = False) -> bool:
            if isinstance(val, bool):
                return val
            if val is None:
                return default
            if isinstance(val, (int, float)):
                return bool(val != 0)
            s = str(val).strip().lower()
            if s in {"false", "0", "no", "off", "none", ""}:
                return False
            if s in {"true", "1", "yes", "on"}:
                return True
            return default

        return cls(
            ui_mode=str(raw.get("ui_mode", "dev") or "dev"),
            language=str(raw.get("language", "en") or "en"),
            cli_language=str(raw.get("cli_language", "en") or "en"),
            theme_pref=str(raw.get("theme_pref", "light") or "light"),
            dashboard_poll_seconds=raw.get("dashboard_poll_seconds", 5),
            display_timezone=str(raw.get("display_timezone", "Asia/Shanghai") or "Asia/Shanghai"),
            compact_tables=_b(raw.get("compact_tables"), False),
            llm_provider=provider,
            llm_model=str(raw.get("llm_model", "") or ""),
            llm_base_url=str(raw.get("llm_base_url", "") or ""),
            llm_enabled=_b(raw.get("llm_enabled"), True),
            llm_cost_cap_usd=raw.get("llm_cost_cap_usd", 10.0),
            llm_temperature=raw.get("llm_temperature", 0.1),
            llm_max_tokens=raw.get("llm_max_tokens", 1024),
            llm_refresh_minutes=raw.get("llm_refresh_minutes", 30),
            llm_max_age_minutes=raw.get("llm_max_age_minutes", 60),
            llm_timeout_seconds=raw.get("llm_timeout_seconds", 30),
            llm_news_lookback_hours=raw.get("llm_news_lookback_hours", 48),
            llm_json_fallback=_b(raw.get("llm_json_fallback"), True),
            market_track=track_raw,
            venue=venue_raw,
            us_session_mode=str(raw.get("us_session_mode", "23h") or "23h"),
            strategy_mode=str(raw.get("strategy_mode", "core_index") or "core_index"),
            crypto_strategy_mode=str(raw.get("crypto_strategy_mode", "pure_math_cta") or "pure_math_cta").strip().lower(),
            benchmark_symbol=str(raw.get("benchmark_symbol", "QQQ") or "QQQ"),
            paper_capital_usd=raw.get("paper_capital_usd", 10_000.0),
            crypto_universe=raw.get("crypto_universe", DEFAULT_CRYPTO_UNIVERSE),
            us_custom_universe=raw.get("us_custom_universe", ()),
            dynamic_universe_enabled=_b(raw.get("dynamic_universe_enabled"), True),
            strategy_overrides=raw.get("strategy_overrides", {}),
            risk_overrides=raw.get("risk_overrides", {}),
            alpha_x_overrides=raw.get("alpha_x_overrides", {}),
            hardware_overrides=raw.get("hardware_overrides", {}),
            network_overrides=raw.get("network_overrides", {}),
            plugin_overrides=raw.get("plugin_overrides", {}),
            allow_expert_override=_b(raw.get("allow_expert_override"), False),
            webhook_enabled=_b(raw.get("webhook_enabled"), False),
            webhook_events=raw.get("webhook_events", ("fill", "stop_loss", "crash")),
            log_level=str(raw.get("log_level", "INFO") or "INFO"),
            journal_retention_days=raw.get("journal_retention_days", 180),
            dashboard_port=raw.get("dashboard_port", 8770),
            http_proxy_url=str(raw.get("http_proxy_url", "") or ""),
            api_timeout_seconds=raw.get("api_timeout_seconds", 15),
            api_max_retries=raw.get("api_max_retries", 3),
            dry_run_orders=_b(raw.get("dry_run_orders"), False),
            debug_trace_payloads=_b(raw.get("debug_trace_payloads"), False),
            exp_black_swan_enabled=_b(raw.get("exp_black_swan_enabled"), True),
            exp_gex_rnd_enabled=_b(raw.get("exp_gex_rnd_enabled"), True),
            exp_ic_debate_enabled=_b(raw.get("exp_ic_debate_enabled"), False),
            exp_rmt_fisher_rao_enabled=_b(raw.get("exp_rmt_fisher_rao_enabled"), True),
            ibkr_gateway_url=str(raw.get("ibkr_gateway_url", "https://127.0.0.1:5000/v1/api") or ""),
            ibkr_verify_ssl=_b(raw.get("ibkr_verify_ssl"), False),
            ibkr_account_id=str(raw.get("ibkr_account_id", "") or ""),
            venue_base_url=str(raw.get("venue_base_url", "") or ""),
            tradfi_kline_source=str(raw.get("tradfi_kline_source", "auto") or "auto"),
            crypto_kline_source=str(raw.get("crypto_kline_source", "auto") or "auto"),
            kline_fallback_enabled=_b(raw.get("kline_fallback_enabled"), True),
            tradfi_kline_custom_url=str(raw.get("tradfi_kline_custom_url", "") or ""),
            tradfi_kline_custom_format=str(raw.get("tradfi_kline_custom_format", "auto") or "auto"),
            tradfi_kline_custom_auth_header=str(raw.get("tradfi_kline_custom_auth_header", "Authorization") or "Authorization"),
            crypto_kline_custom_url=str(raw.get("crypto_kline_custom_url", "") or ""),
            crypto_kline_custom_format=str(raw.get("crypto_kline_custom_format", "auto") or "auto"),
            crypto_kline_custom_auth_header=str(raw.get("crypto_kline_custom_auth_header", "Authorization") or "Authorization"),
            workspace_partition=str(raw.get("workspace_partition", "") or ""),
            crypto_exec_mode=str(raw.get("crypto_exec_mode", "usdm_futures") or "usdm_futures"),
            crypto_scan_pool=str(raw.get("crypto_scan_pool", "crypto_major") or "crypto_major"),
            crypto_trade_scope=str(raw.get("crypto_trade_scope", "crypto_major") or "crypto_major"),
            crypto_leverage_mode=str(raw.get("crypto_leverage_mode", "auto") or "auto"),
            tradfi_perp_universe=raw.get("tradfi_perp_universe", DEFAULT_TRADFI_PERP_UNIVERSE),
            futures_leverage=raw.get("futures_leverage", 3),
            futures_allow_high_leverage_sandbox=_b(raw.get("futures_allow_high_leverage_sandbox"), False),
            futures_margin_mode="ISOLATED",
            futures_max_risk_per_trade_pct=raw.get("futures_max_risk_per_trade_pct", 1.5),
            futures_live_capital_cap_usd=raw.get("futures_live_capital_cap_usd", 100.0),
            crypto_sub_tab=str(raw.get("crypto_sub_tab", "derivatives") or "derivatives"),
            crypto_risk_profile=str(raw.get("crypto_risk_profile", "standard") or "standard"),
            crypto_paper_capital_usd=raw.get("crypto_paper_capital_usd", 10_000.0),
            crypto_maker_only_entry=_b(raw.get("crypto_maker_only_entry"), True),
            crypto_breakeven_r=raw.get("crypto_breakeven_r", 1.65),
            crypto_trailing_atr_mult=raw.get("crypto_trailing_atr_mult", 1.8),
            crypto_live_max_dd_stop_pct=raw.get("crypto_live_max_dd_stop_pct", 20.0),
            crypto_ws_fast_mode=_b(raw.get("crypto_ws_fast_mode"), True),
            crypto_reconcile_enabled=_b(raw.get("crypto_reconcile_enabled"), False),
            crypto_reconcile_interval_seconds=raw.get("crypto_reconcile_interval_seconds", 30.0),
            crypto_reconcile_kill_on_critical=_b(raw.get("crypto_reconcile_kill_on_critical"), True),
            crypto_private_ws_enabled=_b(raw.get("crypto_private_ws_enabled"), False),
            crypto_private_ws_stale_seconds=raw.get("crypto_private_ws_stale_seconds", 60.0),
            execution_mode=str(raw.get("execution_mode", "paper") or "paper"),
            live_auto_trade_enabled=_b(raw.get("live_auto_trade_enabled"), False),
            live_unlock_all_strategies=_b(raw.get("live_unlock_all_strategies"), False),
            live_tradfi_capital_cap_usd=raw.get("live_tradfi_capital_cap_usd", 100.0),
            prediction_paper_capital_usd=raw.get("prediction_paper_capital_usd", 1000.0),
            prediction_min_edge_pct=raw.get("prediction_min_edge_pct", 6.0),
            prediction_kelly_fraction=raw.get("prediction_kelly_fraction", 0.25),
            prediction_horizon=str(raw.get("prediction_horizon", "near_60d") or "near_60d"),
            prediction_auto_enabled=_b(raw.get("prediction_auto_enabled"), False),
            prediction_auto_interval_sec=raw.get("prediction_auto_interval_sec", 1),
            prediction_auto_min_edge_pct=raw.get("prediction_auto_min_edge_pct", 5.0),
            prediction_auto_max_open=raw.get("prediction_auto_max_open", 4),
            prediction_early_tp_prob=raw.get("prediction_early_tp_prob", 0.95),
            prediction_daily_loss_cap_pct=raw.get("prediction_daily_loss_cap_pct", 15.0),
            prediction_max_stake_usd=raw.get("prediction_max_stake_usd", 50.0),
            prediction_require_clob_l2=_b(raw.get("prediction_require_clob_l2"), True),
            prediction_strategy_profile=str(raw.get("prediction_strategy_profile", "sniper_85") or "sniper_85"),
            prediction_alpha_mode=str(raw.get("prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha"),
            prediction_allow_mid_sl=_b(raw.get("prediction_allow_mid_sl"), False),
            prediction_live_provider=str(raw.get("prediction_live_provider", "polymarket") or "polymarket"),
            prediction_live_enabled=_b(raw.get("prediction_live_enabled"), False),
            live_manual_acknowledged_at=str(raw.get("live_manual_acknowledged_at", "") or ""),
            observation_started_utc=str(raw.get("observation_started_utc", "") or ""),
            observation_window_days=raw.get("observation_window_days", 14),
            observation_note=str(raw.get("observation_note", "") or ""),
            github_update_enabled=_b(raw.get("github_update_enabled"), False),
            github_update_notify=_b(raw.get("github_update_notify"), True),
            cloud_executor_enabled=_b(raw.get("cloud_executor_enabled"), False),
            cloud_executor_url=str(raw.get("cloud_executor_url", "") or "").strip(),
            cloud_executor_region=str(raw.get("cloud_executor_region", "aws-tokyo") or "aws-tokyo").strip(),
            github_update_channel=str(raw.get("github_update_channel", "releases") or "releases"),
            github_update_repo=str(raw.get("github_update_repo", "") or ""),
            github_update_branch=str(raw.get("github_update_branch", "master") or "master"),
            github_update_poll_minutes=raw.get("github_update_poll_minutes", 30),
            github_webhook_enabled=_b(raw.get("github_webhook_enabled"), False),
            updated_at=str(raw.get("updated_at", "") or ""),
        )


def _runtime_config_lock_path(cfg_path: Path) -> Path:
    return cfg_path.with_suffix(".lock")


def _load_runtime_config_unlocked(cfg_path: Path) -> UserRuntimeConfig:
    if not cfg_path.is_file():
        return UserRuntimeConfig()
    raw = safe_read_json(cfg_path, default=None, backup_corrupt=True)
    return UserRuntimeConfig.from_dict(raw if isinstance(raw, dict) else None)


def _is_broad_universe_risk_override(ro: dict[str, Any] | None) -> bool:
    """识别历史宽基策略（如 broad_quant_50）残留的极小单仓上限与超大持仓数覆写。"""
    if not isinstance(ro, dict) or not ro:
        return False
    mp_pct = finite_float(ro.get("max_position_pct"))
    mp_cnt = finite_float(ro.get("max_positions"))
    return (mp_pct is not None and mp_pct <= 0.05 + 1e-9) and (mp_cnt is not None and mp_cnt >= 30.0)


def _strip_mismatched_risk_overrides(cfg: UserRuntimeConfig, *, prev_strategy_mode: str | None = None) -> None:
    """策略切换或切至 pure_math_cta 时清理不匹配的宽基残留 risk_overrides，避免仓位被锁死在 3%。"""
    ro = cfg.risk_overrides
    if not isinstance(ro, dict) or not ro:
        return
    switched = prev_strategy_mode is not None and str(prev_strategy_mode).strip() != str(cfg.strategy_mode).strip()
    if (cfg.strategy_mode == "pure_math_cta" and _is_broad_universe_risk_override(ro)) or (
        switched and _is_broad_universe_risk_override(ro) and cfg.strategy_mode != "broad_quant_50"
    ):
        cleaned = dict(ro)
        cleaned.pop("max_position_pct", None)
        cleaned.pop("max_positions", None)
        cfg.risk_overrides = cleaned


def _save_runtime_config_unlocked(
    cfg: UserRuntimeConfig,
    cfg_path: Path,
    *,
    prev_strategy_mode: str | None = None,
) -> UserRuntimeConfig:
    clean_cfg = UserRuntimeConfig.from_dict(cfg.to_dict())
    _strip_mismatched_risk_overrides(clean_cfg, prev_strategy_mode=prev_strategy_mode)
    clean_cfg.updated_at = datetime.now(timezone.utc).isoformat()
    atomic_write_json(cfg_path, clean_cfg.to_dict(), indent=2)
    return clean_cfg


def load_runtime_config(path: Path | str | None = None) -> UserRuntimeConfig:
    """安全加载用户运行期配置；瞬态文件锁冲突自动重试，损坏文件自动备份并回退至安全默认值。"""
    cfg_path = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    if not cfg_path.exists():
        return UserRuntimeConfig()
    lock_path = _runtime_config_lock_path(cfg_path)
    try:
        with FileLock(lock_path):
            return _load_runtime_config_unlocked(cfg_path)
    except TimeoutError:
        return _load_runtime_config_unlocked(cfg_path)


def save_runtime_config(cfg: UserRuntimeConfig, path: Path | str | None = None) -> Path:
    """校验并原子写入用户运行期配置（受统一 .lock 文件锁保护）。"""
    cfg_path = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _runtime_config_lock_path(cfg_path)
    with FileLock(lock_path):
        prev_mode = _load_runtime_config_unlocked(cfg_path).strategy_mode if cfg_path.is_file() else None
        _save_runtime_config_unlocked(cfg, cfg_path, prev_strategy_mode=prev_mode)
    return cfg_path


def update_runtime_config_atomic(
    mutator: Callable[[UserRuntimeConfig], Any],
    path: Path | str | None = None,
) -> UserRuntimeConfig:
    """在统一文件锁保护下原子执行“读取 -> mutator 修改 -> 校验落盘”，防止并发写丢失更新。"""
    cfg_path = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _runtime_config_lock_path(cfg_path)
    with FileLock(lock_path):
        current = _load_runtime_config_unlocked(cfg_path)
        prev_mode = current.strategy_mode
        mutated = mutator(current)
        if isinstance(mutated, UserRuntimeConfig):
            candidate = mutated
        elif isinstance(mutated, dict):
            merged = current.to_dict()
            merged.update(mutated)
            candidate = UserRuntimeConfig.from_dict(merged)
        else:
            candidate = current
        return _save_runtime_config_unlocked(candidate, cfg_path, prev_strategy_mode=prev_mode)


def build_alpha_params(
    max_positions: int,
    overrides: dict[str, Any] | None = None,
    *,
    mode: str = "paper",
):
    """结合开发者参数覆盖构造 AlphaParams（非模拟盘一律锁死 calm_bull_leverage=1.0）。"""
    from quant_system.strategy.alpha_stock_swing import AlphaParams

    clean = _sanitize_override_dict(overrides or {}, "strategy") if mode == "paper" else {}
    kwargs: dict[str, Any] = {"max_positions": max(1, int(max_positions))}
    allowed_fields = {
        "experimental_mode",
        "calm_bull_leverage",
        "calm_bull_vix_max",
        "vix_backwardation_th",
        "vix_backwardation_mult",
        "hard_stop_min_pct",
        "hard_stop_max_pct",
        "trail_activate_gain",
        "score_power",
    }
    for k in allowed_fields:
        if k in clean:
            kwargs[k] = clean[k]
    if mode != "paper":
        kwargs["calm_bull_leverage"] = 1.0
    if "hard_stop_min_pct" in kwargs and "hard_stop_max_pct" in kwargs:
        if kwargs["hard_stop_min_pct"] > kwargs["hard_stop_max_pct"]:
            kwargs["hard_stop_max_pct"] = kwargs["hard_stop_min_pct"]
    return AlphaParams(**kwargs)


def apply_developer_overrides_to_settings(cfg, rt_cfg: UserRuntimeConfig):
    """将开发者调参安全透传至 Settings；实盘 mode=='live' 严禁放宽任何风控与资金硬红线。"""
    from dataclasses import replace

    updates: dict[str, Any] = {
        # 纯数学 CTA 不强依赖 LLM（本地 Ollama 离线或超时绝不可阻断纯数学买入信号）
        "llm_required": False if cfg.strategy_mode == "pure_math_cta" else bool(rt_cfg.llm_enabled),
        "llm_cost_cap_usd": float(rt_cfg.llm_cost_cap_usd),
        "llm_refresh_minutes": int(rt_cfg.llm_refresh_minutes),
        "llm_max_age_minutes": int(rt_cfg.llm_max_age_minutes),
        "us_session_mode": str(getattr(rt_cfg, "us_session_mode", "23h") or "23h"),
    }
    if cfg.mode != "paper":
        return replace(cfg, **updates)

    ro = dict(rt_cfg.risk_overrides or {})
    if cfg.strategy_mode == "pure_math_cta" and _is_broad_universe_risk_override(ro):
        ro.pop("max_position_pct", None)
        ro.pop("max_positions", None)
    for k in (
        "max_positions",
        "max_position_pct",
        "intraday_stop_loss_pct",
        "max_orders_per_day",
        "max_spread_bps",
        "limit_offset_bps",
        "max_limit_deviation_pct",
        "max_quote_age_s",
        "loop_seconds",
        "extended_max_spread_bps",
        "overnight_max_spread_bps",
        "extended_position_scale",
        "overnight_position_scale",
        "extended_limit_offset_bps",
        "extended_auction_buffer_enabled",
        "extended_paper_extra_slip_bps",
        "overnight_paper_extra_slip_bps",
    ):
        if k in ro:
            updates[k] = ro[k]
    if "daily_loss_limit_pct" in ro:
        updates["daily_loss_limit_usd"] = round(float(cfg.capital_usd) * float(ro["daily_loss_limit_pct"]), 2)

    so = rt_cfg.strategy_overrides or {}
    if "calm_bull_leverage" in so and cfg.strategy_mode == "alpha_stock_swing":
        lev = round(min(1.35, max(1.0, float(so["calm_bull_leverage"]))), 2)
        if rt_cfg.market_track != "crypto_spot":
            updates["paper_max_gross_leverage"] = lev
            updates["paper_calm_bull_margin_enabled"] = lev > 1.0 + 1e-6

    if rt_cfg.market_track == "us_equity" and cfg.strategy_mode in {
        "alpha_stock_swing",
        "intraday_pulse",
        "core_index",
        "intraday",
    }:
        if rt_cfg.us_custom_universe:
            updates["universe"] = tuple(rt_cfg.us_custom_universe)
        elif cfg.strategy_mode in {"alpha_stock_swing", "intraday_pulse"} and getattr(rt_cfg, "dynamic_universe_enabled", True):
            try:
                from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

                dyn = resolve_active_dynamic_universe()
                eff_uni = tuple(dyn.get("effective_universe") or ())
                if eff_uni:
                    updates["universe"] = eff_uni
            except Exception:  # noqa: BLE001
                pass

    return replace(cfg, **updates)
