"""用户运行期配置中心：多模型 LLM 预设、5 大券商/交易所通道预设与原子持久化。"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import FileLock, atomic_write_json, finite_float
from quant_system.paths import RUNTIME

DEFAULT_RUNTIME_CONFIG_PATH = RUNTIME / "user_config.json"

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

LLM_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "label": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/chat/completions",
        "default_model": "deepseek-chat",
        "secret_name": "deepseek_api_key",
        "env_var": "DEEPSEEK_API_KEY",
        "input_usd_per_m": 0.27,
        "output_usd_per_m": 1.10,
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1/chat/completions",
        "default_model": "gpt-4o-mini",
        "secret_name": "openai_api_key",
        "env_var": "OPENAI_API_KEY",
        "input_usd_per_m": 0.15,
        "output_usd_per_m": 0.60,
        "requires_key": True,
    },
    "openrouter": {
        "label": "OpenRouter (Claude/GPT聚合)",
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "anthropic/claude-3.5-haiku",
        "secret_name": "openrouter_api_key",
        "env_var": "OPENROUTER_API_KEY",
        "input_usd_per_m": 0.80,
        "output_usd_per_m": 4.00,
        "requires_key": True,
    },
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "default_model": "gemini-2.5-flash",
        "secret_name": "gemini_api_key",
        "env_var": "GEMINI_API_KEY",
        "input_usd_per_m": 0.15,
        "output_usd_per_m": 0.60,
        "requires_key": True,
    },
    "qwen": {
        "label": "阿里通义千问 (百炼)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "default_model": "qwen-plus",
        "secret_name": "qwen_api_key",
        "env_var": "DASHSCOPE_API_KEY",
        "input_usd_per_m": 0.12,
        "output_usd_per_m": 0.36,
        "requires_key": True,
    },
    "siliconflow": {
        "label": "硅基流动 (SiliconFlow)",
        "base_url": "https://api.siliconflow.cn/v1/chat/completions",
        "default_model": "deepseek-ai/DeepSeek-V3",
        "secret_name": "siliconflow_api_key",
        "env_var": "SILICONFLOW_API_KEY",
        "input_usd_per_m": 0.20,
        "output_usd_per_m": 0.80,
        "requires_key": True,
    },
    "ollama": {
        "label": "Ollama 本地离线模型 ($0)",
        "base_url": "http://127.0.0.1:11434/v1/chat/completions",
        "default_model": "qwen2.5:7b",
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
}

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
        "max": 2048,
        "default": 1024,
        "label": "单次最大输出 Tokens",
        "desc": "限制每次风险灯评估输出长度与单次预扣费用",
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
        "label": "V4.5 实验数学模式",
        "desc": "csevo=三宇宙反事实自进化 | wdro=拓扑鲁棒凸优化 | sym_evo=纯符号遗传 | off=纯V3规则",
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
    # 引擎与模拟盘风控微调参数（实盘永久锁定硬门禁）
    "max_positions": {
        "group": "risk",
        "type": "int",
        "min": 1,
        "max": 12,
        "default": 3,
        "label": "最大同时持仓槽位",
        "desc": "模拟盘最大并发持仓数量",
    },
    "max_position_pct": {
        "group": "risk",
        "type": "float",
        "min": 0.10,
        "max": 1.00,
        "default": 0.58,
        "label": "单标的仓位上限比例",
        "desc": "单只标的占账户净值最大比例",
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
    "loop_seconds": {
        "group": "risk",
        "type": "int",
        "min": 10,
        "max": 600,
        "default": 60,
        "label": "引擎盯盘轮询周期 (秒)",
        "desc": "每轮采集盘口与信号评估的间隔秒数",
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


@dataclass
class UserRuntimeConfig:
    """用户可视化与开发者命令行共用的运行期配置。"""

    ui_mode: str = "dev"  # "dev" | "beginner"
    llm_provider: str = "deepseek"
    llm_model: str = ""
    llm_base_url: str = ""
    llm_enabled: bool = True
    llm_cost_cap_usd: float = 10.0
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1024
    llm_refresh_minutes: int = 30
    llm_max_age_minutes: int = 60

    market_track: str = "us_equity"
    venue: str = ""
    strategy_mode: str = "core_index"
    paper_capital_usd: float = 10_000.0
    crypto_universe: tuple[str, ...] = field(default_factory=lambda: DEFAULT_CRYPTO_UNIVERSE)
    us_custom_universe: tuple[str, ...] = ()
    strategy_overrides: dict[str, Any] = field(default_factory=dict)
    risk_overrides: dict[str, Any] = field(default_factory=dict)

    ibkr_gateway_url: str = "https://127.0.0.1:5000/v1/api"
    ibkr_verify_ssl: bool = False
    ibkr_account_id: str = ""
    venue_base_url: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        mode = str(self.ui_mode or "dev").strip().lower()
        self.ui_mode = mode if mode in {"dev", "beginner"} else "dev"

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
        self.llm_max_tokens = int(round(min(2048, max(128, mtok if mtok is not None else 1024))))

        ref_m = finite_float(self.llm_refresh_minutes, default=30)
        self.llm_refresh_minutes = int(round(min(180, max(5, ref_m if ref_m is not None else 30))))

        age_m = finite_float(self.llm_max_age_minutes, default=60)
        self.llm_max_age_minutes = int(round(min(360, max(max(15, self.llm_refresh_minutes), age_m if age_m is not None else 60))))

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

        paper_cap = finite_float(self.paper_capital_usd, default=10_000.0)
        self.paper_capital_usd = round(max(10.0, paper_cap if paper_cap is not None else 10_000.0), 2)

        self.crypto_universe = _clean_universe(self.crypto_universe, fallback=DEFAULT_CRYPTO_UNIVERSE, strip_dash=True)
        self.us_custom_universe = _clean_universe(self.us_custom_universe, fallback=(), strip_dash=False)
        self.strategy_overrides = _sanitize_override_dict(self.strategy_overrides, "strategy")
        if (
            "hard_stop_min_pct" in self.strategy_overrides
            and "hard_stop_max_pct" in self.strategy_overrides
            and self.strategy_overrides["hard_stop_min_pct"] > self.strategy_overrides["hard_stop_max_pct"]
        ):
            self.strategy_overrides["hard_stop_max_pct"] = self.strategy_overrides["hard_stop_min_pct"]
        self.risk_overrides = _sanitize_override_dict(self.risk_overrides, "risk")

        self.ibkr_gateway_url = _clean_url(
            self.ibkr_gateway_url,
            default="https://127.0.0.1:5000/v1/api",
        )
        self.ibkr_verify_ssl = bool(self.ibkr_verify_ssl)
        self.ibkr_account_id = str(self.ibkr_account_id or "").strip()[:32]
        self.venue_base_url = _clean_url(self.venue_base_url, default="")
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "ui_mode": self.ui_mode,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "llm_enabled": self.llm_enabled,
            "llm_cost_cap_usd": self.llm_cost_cap_usd,
            "llm_temperature": self.llm_temperature,
            "llm_max_tokens": self.llm_max_tokens,
            "llm_refresh_minutes": self.llm_refresh_minutes,
            "llm_max_age_minutes": self.llm_max_age_minutes,
            "market_track": self.market_track,
            "venue": self.venue,
            "strategy_mode": self.strategy_mode,
            "paper_capital_usd": self.paper_capital_usd,
            "crypto_universe": list(self.crypto_universe),
            "us_custom_universe": list(self.us_custom_universe),
            "strategy_overrides": dict(self.strategy_overrides),
            "risk_overrides": dict(self.risk_overrides),
            "ibkr_gateway_url": self.ibkr_gateway_url,
            "ibkr_verify_ssl": self.ibkr_verify_ssl,
            "ibkr_account_id": "",
            "venue_base_url": self.venue_base_url,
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
        return cls(
            ui_mode=str(raw.get("ui_mode", "dev") or "dev"),
            llm_provider=provider,
            llm_model=str(raw.get("llm_model", "") or ""),
            llm_base_url=str(raw.get("llm_base_url", "") or ""),
            llm_enabled=bool(raw.get("llm_enabled", True)),
            llm_cost_cap_usd=raw.get("llm_cost_cap_usd", 10.0),
            llm_temperature=raw.get("llm_temperature", 0.1),
            llm_max_tokens=raw.get("llm_max_tokens", 1024),
            llm_refresh_minutes=raw.get("llm_refresh_minutes", 30),
            llm_max_age_minutes=raw.get("llm_max_age_minutes", 60),
            market_track=track_raw,
            venue=venue_raw,
            strategy_mode=str(raw.get("strategy_mode", "core_index") or "core_index"),
            paper_capital_usd=raw.get("paper_capital_usd", 10_000.0),
            crypto_universe=raw.get("crypto_universe", DEFAULT_CRYPTO_UNIVERSE),
            us_custom_universe=raw.get("us_custom_universe", ()),
            strategy_overrides=raw.get("strategy_overrides", {}),
            risk_overrides=raw.get("risk_overrides", {}),
            ibkr_gateway_url=str(raw.get("ibkr_gateway_url", "https://127.0.0.1:5000/v1/api") or ""),
            ibkr_verify_ssl=bool(raw.get("ibkr_verify_ssl", False)),
            ibkr_account_id=str(raw.get("ibkr_account_id", "") or ""),
            venue_base_url=str(raw.get("venue_base_url", "") or ""),
            updated_at=str(raw.get("updated_at", "") or ""),
        )


def load_runtime_config(path: Path | str | None = None) -> UserRuntimeConfig:
    """安全加载用户运行期配置；文件缺失或损坏时自动回退至安全默认值。"""
    import json

    target = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    if not target.is_file():
        return UserRuntimeConfig()
    lock_path = target.with_suffix(target.suffix + ".lock")
    try:
        with FileLock(lock_path):
            raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TimeoutError):
        return UserRuntimeConfig()
    return UserRuntimeConfig.from_dict(raw if isinstance(raw, dict) else None)


def save_runtime_config(cfg: UserRuntimeConfig, path: Path | str | None = None) -> Path:
    """校验并原子写入用户运行期配置。"""
    target = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    clean_cfg = UserRuntimeConfig.from_dict(cfg.to_dict())
    clean_cfg.updated_at = datetime.now(timezone.utc).isoformat()
    lock_path = target.with_suffix(target.suffix + ".lock")
    with FileLock(lock_path):
        atomic_write_json(target, clean_cfg.to_dict(), indent=2)
    return target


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
        "llm_required": bool(rt_cfg.llm_enabled),
        "llm_cost_cap_usd": float(rt_cfg.llm_cost_cap_usd),
        "llm_refresh_minutes": int(rt_cfg.llm_refresh_minutes),
        "llm_max_age_minutes": int(rt_cfg.llm_max_age_minutes),
    }
    if cfg.mode != "paper":
        return replace(cfg, **updates)

    ro = rt_cfg.risk_overrides or {}
    for k in (
        "max_positions",
        "max_position_pct",
        "intraday_stop_loss_pct",
        "max_spread_bps",
        "limit_offset_bps",
        "max_limit_deviation_pct",
        "loop_seconds",
    ):
        if k in ro:
            updates[k] = ro[k]

    so = rt_cfg.strategy_overrides or {}
    if "calm_bull_leverage" in so and cfg.strategy_mode == "alpha_stock_swing":
        lev = round(min(1.35, max(1.0, float(so["calm_bull_leverage"]))), 2)
        if rt_cfg.market_track != "crypto_spot":
            updates["paper_max_gross_leverage"] = lev
            updates["paper_calm_bull_margin_enabled"] = lev > 1.0 + 1e-6

    if rt_cfg.market_track == "us_equity" and rt_cfg.us_custom_universe:
        if cfg.strategy_mode in {"alpha_stock_swing", "core_index", "intraday"}:
            updates["universe"] = tuple(rt_cfg.us_custom_universe)

    return replace(cfg, **updates)
