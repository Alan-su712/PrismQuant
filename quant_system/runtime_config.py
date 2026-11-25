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


def _clean_universe(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return DEFAULT_CRYPTO_UNIVERSE
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        sym = str(item or "").strip().upper().replace("-", "").replace("/", "")
        if sym and _SYMBOL_RE.match(sym) and sym not in seen:
            seen.add(sym)
            cleaned.append(sym)
    return tuple(cleaned) if cleaned else DEFAULT_CRYPTO_UNIVERSE


@dataclass
class UserRuntimeConfig:
    """用户可视化选择的 LLM 引擎与市场通道运行期配置。"""

    llm_provider: str = "deepseek"
    llm_model: str = ""
    llm_base_url: str = ""
    llm_enabled: bool = True
    llm_cost_cap_usd: float = 10.0

    market_track: str = "us_equity"
    venue: str = ""
    strategy_mode: str = "core_index"
    paper_capital_usd: float = 10_000.0
    crypto_universe: tuple[str, ...] = field(default_factory=lambda: DEFAULT_CRYPTO_UNIVERSE)

    ibkr_gateway_url: str = "https://127.0.0.1:5000/v1/api"
    ibkr_verify_ssl: bool = False
    ibkr_account_id: str = ""
    venue_base_url: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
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

        self.crypto_universe = _clean_universe(self.crypto_universe)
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
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "llm_enabled": self.llm_enabled,
            "llm_cost_cap_usd": self.llm_cost_cap_usd,
            "market_track": self.market_track,
            "venue": self.venue,
            "strategy_mode": self.strategy_mode,
            "paper_capital_usd": self.paper_capital_usd,
            "crypto_universe": list(self.crypto_universe),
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
            llm_provider=provider,
            llm_model=str(raw.get("llm_model", "") or ""),
            llm_base_url=str(raw.get("llm_base_url", "") or ""),
            llm_enabled=bool(raw.get("llm_enabled", True)),
            llm_cost_cap_usd=raw.get("llm_cost_cap_usd", 10.0),
            market_track=track_raw,
            venue=venue_raw,
            strategy_mode=str(raw.get("strategy_mode", "core_index") or "core_index"),
            paper_capital_usd=raw.get("paper_capital_usd", 10_000.0),
            crypto_universe=raw.get("crypto_universe", DEFAULT_CRYPTO_UNIVERSE),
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
