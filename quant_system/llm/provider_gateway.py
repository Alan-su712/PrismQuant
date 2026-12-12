"""统一多模型 LLM 网关：支持 DeepSeek / OpenAI / OpenRouter / Gemini / Qwen / SiliconFlow / Ollama / 自定义接口。"""

from __future__ import annotations

import json
import re
import time
import urllib.error
from datetime import datetime
from pathlib import Path
from typing import Callable

from quant_system.llm.deepseek_client import (
    STALE_RESERVATION_SECONDS,
    DeepSeekClient,
    DeepSeekError,
    _default_http_post,
)
from quant_system.runtime_config import LLM_PROVIDER_PRESETS, UserRuntimeConfig, load_runtime_config
from quant_system.secrets_store import get_secret

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", flags=re.DOTALL | re.IGNORECASE)


def strip_json_fences(raw_text: str) -> str:
    """剥离 <think> 思考块与 ```json ... ``` 代码块包裹，提取纯净 JSON 文本。"""
    text = _THINK_BLOCK_RE.sub("", str(raw_text or "")).strip()
    if not text:
        return ""
    fenced = _FENCED_JSON_RE.search(text)
    if fenced:
        candidate = fenced.group(1).strip()
        if candidate:
            return candidate
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            inner = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
            if inner:
                return inner
    return text


def _resolve_provider_key(
    provider: str,
    *,
    secrets_path: Path | None = None,
    api_key_override: str | None = None,
) -> str:
    if api_key_override is not None:
        return str(api_key_override).strip()
    preset = LLM_PROVIDER_PRESETS.get(provider, LLM_PROVIDER_PRESETS["deepseek"])
    secret_name = str(preset.get("secret_name") or "").strip()
    env_var = str(preset.get("env_var") or "").strip() or None
    if not secret_name and not env_var:
        return ""
    return get_secret(secret_name, env_var=env_var, path=secrets_path)


class UnifiedLLMClient(DeepSeekClient):
    """兼容 LLMRiskFilter 的统一多模型客户端。"""

    def __init__(
        self,
        cfg: UserRuntimeConfig | None = None,
        *,
        usage_path: Path | None = None,
        lock_path: Path | None = None,
        cap_usd: float | None = None,
        key_provider: Callable[[], str] | None = None,
        http_post: Callable[[str, dict[str, str], bytes, float], dict] | None = None,
        secrets_path: Path | None = None,
        stale_reservation_seconds: float = STALE_RESERVATION_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        runtime_cfg = cfg or load_runtime_config()
        provider = runtime_cfg.llm_provider
        preset = LLM_PROVIDER_PRESETS.get(provider, LLM_PROVIDER_PRESETS["deepseek"])
        api_url = runtime_cfg.resolved_llm_base_url()
        model = runtime_cfg.resolved_llm_model()
        requires_key = bool(preset.get("requires_key", True))
        input_rate = float(preset.get("input_usd_per_m", 0.27))
        output_rate = float(preset.get("output_usd_per_m", 1.10))
        resolved_cap = float(runtime_cfg.llm_cost_cap_usd if cap_usd is None else cap_usd)

        if key_provider is None:
            key_provider = lambda: _resolve_provider_key(provider, secrets_path=secrets_path)

        super().__init__(
            usage_path=usage_path,
            lock_path=lock_path,
            cap_usd=resolved_cap,
            key_provider=key_provider,
            http_post=http_post,
            model=model,
            api_url=api_url,
            provider=provider,
            input_usd_per_m=input_rate,
            output_usd_per_m=output_rate,
            requires_key=requires_key,
            temperature=runtime_cfg.llm_temperature,
            default_max_tokens=runtime_cfg.llm_max_tokens,
            stale_reservation_seconds=stale_reservation_seconds,
            clock=clock,
        )
        self.runtime_config = runtime_cfg
        self._json_mode_rejected = False
        self._schema_mode_rejected = False
        self.ollama_reasoning_effort: str = "none"
        # 真正遵守用户配置的 llm_timeout_seconds（修复父类硬编码 30s 导致本地模型冷加载超时的问题）
        self.request_timeout: float | None = float(runtime_cfg.llm_timeout_seconds)

    def is_compact_local_model(self) -> bool:
        """识别本机 Ollama 轻量小模型（3B–14B，如 qwen3.5:9b），用于启用证据精选与轻量自洽投票。"""
        if self.provider != "ollama":
            return False
        m = str(self.model or "").lower()
        return any(tag in m for tag in ("1b", "2b", "3b", "4b", "7b", "8b", "9b", "12b", "14b", "mini", "small"))

    def release_ollama_vram(self, keep_alive: str = "15s") -> bool:
        """后台调度器跑完本地 Ollama 推理后快速缩短显存驻留（如 15s），避免长占显卡影响日常使用。"""
        if self.provider != "ollama" or not self.api_url or not self.model:
            return False
        base = self.api_url.split("/v1/")[0].rstrip("/")
        url = f"{base}/api/generate"
        body = json.dumps(
            {"model": self.model, "prompt": "", "keep_alive": str(keep_alive)},
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            self._http_post(url, {"Content-Type": "application/json"}, body, 4.0)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _build_headers(self, key: str) -> dict[str, str]:
        headers = super()._build_headers(key)
        if self.provider == "openrouter":
            headers["X-Title"] = "PrismQuant"
        return headers

    def _ollama_native_chat_url(self) -> str:
        raw_url = str(self.api_url or "").strip()
        if "/v1/chat/completions" in raw_url:
            return raw_url.split("/v1/chat/completions", 1)[0].rstrip("/") + "/api/chat"
        return raw_url.rstrip("/") + "/api/chat"

    def _try_ollama_oom_fallback(
        self,
        req_payload: dict,
        headers: dict[str, str],
        eff_timeout: float,
    ) -> dict | None:
        """Ollama 遭遇 CUDA/内存 OOM HTTP 500 时，自动降级至低显存上下文与半卸载/CPU 重试。"""
        chat_url = self._ollama_native_chat_url()
        messages = req_payload.get("messages")
        if not isinstance(messages, list) or not messages:
            return None
        base_opts: dict[str, object] = {
            "num_ctx": 2048,
            "temperature": float(req_payload.get("temperature", 0.1) or 0.1),
        }
        if req_payload.get("max_tokens"):
            base_opts["num_predict"] = int(req_payload["max_tokens"])
        wants_json = isinstance(req_payload.get("response_format"), dict)
        for ngpu in (12, 0):
            native_payload: dict[str, object] = {
                "model": req_payload.get("model") or self.model,
                "messages": messages,
                "stream": False,
                "think": False,
                "keep_alive": "20s",
                "options": {**base_opts, "num_gpu": ngpu},
            }
            if wants_json:
                native_payload["format"] = "json"
            try:
                raw = self._http_post(
                    chat_url,
                    headers,
                    json.dumps(native_payload, ensure_ascii=False).encode("utf-8"),
                    eff_timeout,
                )
            except urllib.error.HTTPError:
                continue
            except Exception:  # noqa: BLE001
                return None
            if isinstance(raw, dict):
                msg = raw.get("message") if isinstance(raw.get("message"), dict) else {}
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    return {
                        "choices": [{"message": {"role": "assistant", "content": content}}],
                        "usage": {
                            "prompt_tokens": int(raw.get("prompt_eval_count") or 0),
                            "completion_tokens": int(raw.get("eval_count") or 0),
                        },
                    }
        return None

    def _send_chat_request(self, payload: dict, headers: dict[str, str], timeout: float = 30.0) -> dict:
        req_payload = dict(payload)
        if self.provider == "ollama" and "reasoning_effort" not in req_payload:
            # 默认 none 防 Qwen3/3.5 思考链超时；深度研投按需切为 low 并放宽 max_tokens/timeout
            req_payload["reasoning_effort"] = str(self.ollama_reasoning_effort or "none")
        if self._schema_mode_rejected and isinstance(req_payload.get("response_format"), dict):
            if req_payload["response_format"].get("type") == "json_schema":
                req_payload["response_format"] = {"type": "json_object"}
        if self._json_mode_rejected:
            req_payload.pop("response_format", None)
        eff_timeout = float(self.request_timeout) if self.request_timeout is not None else float(timeout)
        body = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")
        try:
            return self._http_post(self.api_url, headers, body, eff_timeout)
        except urllib.error.HTTPError as error:
            # Ollama HTTP 500 常见于显存或 Windows 虚拟内存提交不足 (OOM)，尝试轻量降级并给出明确根因
            if self.provider == "ollama" and error.code == 500:
                err_text = ""
                try:
                    err_text = error.read().decode("utf-8", errors="replace").lower()
                except Exception:  # noqa: BLE001
                    err_text = ""
                is_oom = any(
                    tok in err_text
                    for tok in ("out of memory", "failed to allocate", "unable to allocate", "cudamalloc")
                )
                if is_oom:
                    recovered = self._try_ollama_oom_fallback(req_payload, headers, eff_timeout)
                    if recovered is not None:
                        return recovered
                    raise DeepSeekError(
                        "ollama 显存/系统虚拟内存提交不足 (OOM)，请开启 Windows 虚拟内存或切至云端 API"
                    ) from None
            # 若网关不支持 json_schema，先优雅降级回 json_object 重试
            rf = req_payload.get("response_format")
            if error.code in {400, 422} and isinstance(rf, dict) and rf.get("type") == "json_schema":
                self._schema_mode_rejected = True
                downgraded = dict(req_payload)
                downgraded["response_format"] = {"type": "json_object"}
                try:
                    return self._http_post(self.api_url, headers, json.dumps(downgraded, ensure_ascii=False).encode("utf-8"), eff_timeout)
                except urllib.error.HTTPError:
                    pass
            # 部分兼容接口不支持 response_format 或 reasoning_effort，自动降级重试 1 次
            if error.code in {400, 422} and ("response_format" in req_payload or "reasoning_effort" in req_payload):
                self._json_mode_rejected = True
                fallback_payload = {
                    k: v for k, v in req_payload.items() if k not in {"response_format", "reasoning_effort"}
                }
                fallback_body = json.dumps(fallback_payload, ensure_ascii=False).encode("utf-8")
                return self._http_post(self.api_url, headers, fallback_body, eff_timeout)
            raise

    def _parse_json_content(self, raw_text: str) -> dict:
        cleaned = strip_json_fences(raw_text)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end > start:
                parsed = json.loads(cleaned[start : end + 1])
            else:
                raise
        if not isinstance(parsed, dict):
            raise DeepSeekError(f"{self.provider} 返回 JSON 不是对象")
        return parsed

    def complete_json(
        self,
        system: str,
        prompt: str,
        *,
        max_tokens: int | None = None,
        json_schema: dict | None = None,
        schema_name: str = "prismquant_output",
        temperature_override: float | None = None,
    ) -> dict:
        eff = self.default_max_tokens if max_tokens is None else int(max_tokens)
        return super().complete_json(
            system,
            prompt,
            max_tokens=eff,
            json_schema=json_schema,
            schema_name=schema_name,
            temperature_override=temperature_override,
        )


def test_llm_connection(
    cfg: UserRuntimeConfig | None = None,
    *,
    api_key_override: str | None = None,
    timeout: float = 12.0,
    http_post: Callable[[str, dict[str, str], bytes, float], dict] | None = None,
    secrets_path: Path | None = None,
) -> dict:
    """无侵入测试当前配置的 LLM 接口连通性与延迟。"""
    runtime_cfg = cfg or load_runtime_config()
    provider = runtime_cfg.llm_provider
    preset = LLM_PROVIDER_PRESETS.get(provider, LLM_PROVIDER_PRESETS["deepseek"])
    label = str(preset.get("label") or provider)
    api_url = runtime_cfg.resolved_llm_base_url()
    model = runtime_cfg.resolved_llm_model()
    requires_key = bool(preset.get("requires_key", True))
    key = _resolve_provider_key(provider, secrets_path=secrets_path, api_key_override=api_key_override)

    if not api_url or not model:
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": 0.0,
            "message": f"{label} 缺少有效的 Base URL 或模型名称",
        }
    if requires_key and not key:
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": 0.0,
            "message": f"未配置 {label} API Key",
        }

    post_fn = http_post or _default_http_post
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if provider == "openrouter":
        headers["X-Title"] = "PrismQuant"

    payload: dict = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 24,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "Reply with valid JSON object only."},
            {"role": "user", "content": 'Return {"ok": true}'},
        ],
    }
    if provider == "ollama":
        payload["reasoning_effort"] = "none"

    eff_timeout = (
        max(float(timeout), float(runtime_cfg.llm_timeout_seconds), 45.0)
        if provider == "ollama"
        else float(timeout)
    )
    t0 = time.perf_counter()
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            resp = post_fn(api_url, headers, body, eff_timeout)
        except urllib.error.HTTPError as error:
            if error.code in {400, 422}:
                fallback_payload = {
                    k: v for k, v in payload.items() if k not in {"response_format", "reasoning_effort"}
                }
                fallback_body = json.dumps(fallback_payload, ensure_ascii=False).encode("utf-8")
                resp = post_fn(api_url, headers, fallback_body, eff_timeout)
            else:
                raise
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        choices = resp.get("choices") if isinstance(resp, dict) else None
        if not isinstance(choices, list) or not choices:
            return {
                "ok": False,
                "provider": provider,
                "model": model,
                "latency_ms": latency_ms,
                "message": f"{label} 返回结构异常（缺少 choices）",
            }
        return {
            "ok": True,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "message": f"{label} ({model}) 连通正常 ({latency_ms:.0f}ms)",
        }
    except urllib.error.HTTPError as error:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "message": f"{label} 请求被拒绝 (HTTP {error.code})",
        }
    except urllib.error.URLError:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "message": f"{label} 网络连接失败，请检查网络或本地服务端口",
        }
    except Exception as error:  # noqa: BLE001
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "message": f"{label} 连通性测试异常：{type(error).__name__}",
        }


def resolve_llm_runtime(
    *,
    cfg: UserRuntimeConfig | None = None,
    secrets_path: Path | None = None,
) -> dict[str, object]:
    """解析当前激活 LLM 提供商的密钥就绪态与接口元数据（供预测盲测与加密扫描调用）。"""
    runtime_cfg = cfg or load_runtime_config()
    provider = runtime_cfg.llm_provider
    preset = LLM_PROVIDER_PRESETS.get(provider, LLM_PROVIDER_PRESETS["deepseek"])
    requires_key = bool(preset.get("requires_key", True))
    key = _resolve_provider_key(provider, secrets_path=secrets_path)
    api_url = runtime_cfg.resolved_llm_base_url()
    model = runtime_cfg.resolved_llm_model()
    ready = bool(api_url and model and (bool(key) or not requires_key))
    return {
        "ready": ready,
        "provider": provider,
        "model": model,
        "api_url": api_url,
        "requires_key": requires_key,
    }


def call_chat_completion(
    *,
    messages: list[dict[str, str]],
    cfg: UserRuntimeConfig | None = None,
    secrets_path: Path | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    timeout_seconds: float | None = None,
    http_post: Callable[[str, dict[str, str], bytes, float], dict] | None = None,
) -> dict[str, object]:
    """统一受预算硬上限锁保护的结构化 Chat Completion 调用入口。"""
    runtime_cfg = cfg or load_runtime_config()
    client = UnifiedLLMClient(runtime_cfg, secrets_path=secrets_path, http_post=http_post)
    if temperature is not None:
        client.temperature = max(0.0, min(2.0, float(temperature)))
    if timeout_seconds is not None and float(timeout_seconds) > 0:
        client.request_timeout = float(timeout_seconds)
    sys_msg = "Reply with valid JSON object only."
    user_parts: list[str] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").lower()
        content = str(m.get("content") or "")
        if role == "system" and content:
            sys_msg = content
        elif content:
            user_parts.append(content)
    prompt = "\n\n".join(user_parts) if user_parts else "{}"
    parsed = client.complete_json(sys_msg, prompt, max_tokens=max_tokens)
    return {
        "ok": True,
        "provider": client.provider,
        "model": client.model,
        "content": json.dumps(parsed, ensure_ascii=False),
        "parsed": parsed,
    }


test_llm_connection.__test__ = False  # type: ignore[attr-defined]

