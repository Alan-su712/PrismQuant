"""DeepSeek 及 OpenAI 兼容 API 客户端：本地原子费用台账、跨进程锁、过期预留回收与 $10 预算硬上限。"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from quant_system.io_utils import FileLock, atomic_write_json, ensure_utc, finite_float
from quant_system.paths import LLM_LOCK_PATH, LLM_USAGE_PATH
from quant_system.secrets_store import get_secret

DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
MODEL_NAME = "deepseek-flash"
DEFAULT_CAP_USD = 10.0
INPUT_USD_PER_MILLION = 0.30
OUTPUT_USD_PER_MILLION = 1.20
MAX_OUTPUT_TOKENS = 4096
DEFAULT_JSON_MAX_TOKENS = 2048
STALE_RESERVATION_SECONDS = 300.0


class DeepSeekError(RuntimeError):
    """LLM 调用、鉴权、预算超限或格式错误。"""


def api_key() -> str:
    return get_secret("deepseek_api_key", env_var="DEEPSEEK_API_KEY")


def _format_url_error(provider: str, api_url: str, error: urllib.error.URLError) -> str:
    """将底层 URLError 格式化为用户可读错误；本机 Ollama 端口拒连时明确指出服务未启动。"""
    if str(provider or "").strip().lower() == "ollama":
        reason = getattr(error, "reason", None)
        reason_txt = str(reason or error).lower()
        parsed = urllib.parse.urlparse(str(api_url or ""))
        host = (parsed.hostname or "127.0.0.1").strip()
        port = parsed.port or (443 if parsed.scheme == "https" else 11434)
        is_local = host.lower() in {"127.0.0.1", "localhost", "::1"}
        is_refused = (
            isinstance(reason, ConnectionRefusedError)
            or getattr(reason, "winerror", None) == 10061
            or getattr(reason, "errno", None) in {61, 111, 10061}
            or "refused" in reason_txt
            or "拒绝" in reason_txt
        )
        if is_local and (is_refused or isinstance(reason, OSError)):
            return f"ollama 本地服务未启动（{host}:{port}）"
    return f"{provider} 网络连接失败"


def _estimate_reserve(
    prompt: str,
    max_tokens: int,
    *,
    input_usd_per_m: float = INPUT_USD_PER_MILLION,
    output_usd_per_m: float = OUTPUT_USD_PER_MILLION,
) -> float:
    input_tokens = max(256, len(prompt.encode("utf-8")) // 2)
    output_tokens = max(1, int(max_tokens))
    return 2.0 * (
        input_tokens * max(0.0, float(input_usd_per_m))
        + output_tokens * max(0.0, float(output_usd_per_m))
    ) / 1_000_000.0


def _actual_cost(
    prompt_tokens: int,
    completion_tokens: int,
    *,
    input_usd_per_m: float = INPUT_USD_PER_MILLION,
    output_usd_per_m: float = OUTPUT_USD_PER_MILLION,
) -> float:
    return (
        max(0, int(prompt_tokens)) * max(0.0, float(input_usd_per_m))
        + max(0, int(completion_tokens)) * max(0.0, float(output_usd_per_m))
    ) / 1_000_000.0


def _default_http_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> dict:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with open_url_live(req, timeout=timeout) as resp:
        raw = resp.read(2_097_152)
        return json.loads(raw.decode("utf-8"))


class DeepSeekClient:
    """带原子费用台账、跨进程锁和过期预留对账的 LLM 客户端。"""

    def __init__(
        self,
        *,
        usage_path: Path | None = None,
        lock_path: Path | None = None,
        cap_usd: float = DEFAULT_CAP_USD,
        key_provider: Callable[[], str] | None = None,
        http_post: Callable[[str, dict[str, str], bytes, float], dict] | None = None,
        model: str = MODEL_NAME,
        api_url: str = DEEPSEEK_API_URL,
        provider: str = "deepseek",
        input_usd_per_m: float = INPUT_USD_PER_MILLION,
        output_usd_per_m: float = OUTPUT_USD_PER_MILLION,
        requires_key: bool = True,
        temperature: float = 0.1,
        default_max_tokens: int = DEFAULT_JSON_MAX_TOKENS,
        stale_reservation_seconds: float = STALE_RESERVATION_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.usage_path = Path(usage_path or LLM_USAGE_PATH)
        self.lock_path = Path(lock_path or LLM_LOCK_PATH)
        self.cap_usd = float(cap_usd)
        self.provider = str(provider or "deepseek").strip().lower()
        self.model = str(model or "").strip()
        self.api_url = str(api_url or "").strip()
        self.input_usd_per_m = max(0.0, float(input_usd_per_m))
        self.output_usd_per_m = max(0.0, float(output_usd_per_m))
        self.requires_key = bool(requires_key)
        self.temperature = round(min(1.0, max(0.0, float(temperature))), 3)
        self.default_max_tokens = min(MAX_OUTPUT_TOKENS, max(64, int(default_max_tokens)))
        self.stale_reservation_seconds = max(1.0, float(stale_reservation_seconds))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        if key_provider is not None:
            self._key_provider = key_provider
        elif not self.requires_key:
            self._key_provider = lambda: ""
        else:
            self._key_provider = api_key
        self._http_post = http_post or _default_http_post

    @contextmanager
    def _ledger_lock(self):
        with FileLock(self.lock_path):
            yield

    def _reconcile_stale_reservations(self, data: dict) -> bool:
        requests = data.get("requests")
        if not isinstance(requests, list):
            return False
        now_utc = ensure_utc(self._clock())
        released_total = 0.0
        reconciled = False
        for row in requests:
            if not isinstance(row, dict) or row.get("status") != "reserved":
                continue
            at_raw = str(row.get("at") or "").strip()
            is_stale = False
            if not at_raw:
                is_stale = True
            else:
                try:
                    iso_str = at_raw[:-1] + "+00:00" if at_raw.endswith("Z") else at_raw
                    at_dt = ensure_utc(datetime.fromisoformat(iso_str))
                    if (now_utc - at_dt).total_seconds() > self.stale_reservation_seconds:
                        is_stale = True
                except ValueError:
                    is_stale = True
            if is_stale:
                amt = finite_float(row.get("reserved_usd"), default=0.0)
                released_total += max(0.0, amt if amt is not None else 0.0)
                row["status"] = "stale_released"
                row["actual_usd"] = 0.0
                reconciled = True
        if reconciled:
            cur_reserved = float(data.get("reserved_usd", 0.0))
            data["reserved_usd"] = round(max(0.0, cur_reserved - released_total), 6)
        return reconciled

    def _read_ledger(self) -> dict:
        if not self.usage_path.exists():
            return {"cap_usd": self.cap_usd, "spent_usd": 0.0, "reserved_usd": 0.0, "requests": []}
        try:
            data = json.loads(self.usage_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise DeepSeekError("LLM 费用台账读取失败，拒绝发出请求") from None
        if not isinstance(data, dict) or not {"cap_usd", "spent_usd", "reserved_usd", "requests"}.issubset(data):
            raise DeepSeekError("LLM 费用台账结构无效，拒绝发出请求")
        for field in ("cap_usd", "spent_usd", "reserved_usd"):
            try:
                val = float(data[field])
            except (TypeError, ValueError):
                raise DeepSeekError("LLM 费用台账金额无效") from None
            if not math.isfinite(val) or val < 0:
                raise DeepSeekError("LLM 费用台账金额异常")
        if self._reconcile_stale_reservations(data):
            self._write_ledger(data)
        return data

    def _write_ledger(self, data: dict) -> None:
        atomic_write_json(self.usage_path, data, indent=2)

    def usage_summary(self) -> dict:
        try:
            with self._ledger_lock():
                data = self._read_ledger()
        except DeepSeekError as error:
            return {
                "cap_usd": self.cap_usd,
                "spent_usd": None,
                "remaining_usd": None,
                "provider": self.provider,
                "model": self.model,
                "error": str(error),
            }
        cap = min(self.cap_usd, float(data["cap_usd"]))
        spent = float(data["spent_usd"])
        reserved = float(data["reserved_usd"])
        configured = (not self.requires_key) or bool(self._key_provider().strip())
        return {
            "cap_usd": cap,
            "spent_usd": round(spent, 6),
            "reserved_usd": round(reserved, 6),
            "remaining_usd": round(max(0.0, cap - spent - reserved), 6),
            "configured": configured,
            "provider": self.provider,
            "model": self.model,
        }

    def _build_headers(self, key: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _send_chat_request(self, payload: dict, headers: dict[str, str], timeout: float = 30.0) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._http_post(self.api_url, headers, body, timeout)

    def _parse_json_content(self, raw_text: str) -> dict:
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            raise DeepSeekError(f"{self.provider} 返回 JSON 不是对象")
        return parsed

    def _complete_json_attempt(
        self,
        system: str,
        prompt: str,
        *,
        key: str,
        max_tokens: int,
        json_schema: dict | None = None,
        schema_name: str = "prismquant_output",
        temperature_override: float | None = None,
    ) -> tuple[dict | None, bool, int]:
        reserve = _estimate_reserve(
            prompt + system,
            max_tokens,
            input_usd_per_m=self.input_usd_per_m,
            output_usd_per_m=self.output_usd_per_m,
        )
        now_utc = ensure_utc(self._clock())
        req_id = now_utc.strftime("%Y%m%dT%H%M%S%fZ")

        with self._ledger_lock():
            ledger = self._read_ledger()
            cap = min(self.cap_usd, float(ledger["cap_usd"]))
            spent = float(ledger["spent_usd"])
            reserved = float(ledger["reserved_usd"])
            if reserve > 0 and (spent + reserved + reserve > cap):
                raise DeepSeekError(f"LLM 费用已达上限 ${cap:.2f}，拒绝发起调用")
            ledger["reserved_usd"] = round(reserved + reserve, 6)
            ledger["requests"].append({
                "id": req_id,
                "at": now_utc.isoformat(),
                "provider": self.provider,
                "model": self.model,
                "status": "reserved",
                "reserved_usd": round(reserve, 6),
                "actual_usd": 0.0,
            })
            ledger["requests"] = ledger["requests"][-200:]
            self._write_ledger(ledger)

        eff_temp = self.temperature
        if temperature_override is not None:
            eff_temp = round(min(1.0, max(0.0, float(temperature_override))), 3)

        if isinstance(json_schema, dict) and json_schema and self.provider == "ollama":
            resp_fmt: dict = {
                "type": "json_schema",
                "json_schema": {
                    "name": str(schema_name or "prismquant_output"),
                    "strict": True,
                    "schema": json_schema,
                },
            }
        else:
            resp_fmt = {"type": "json_object"}

        payload = {
            "model": self.model,
            "temperature": eff_temp,
            "max_tokens": max_tokens,
            "response_format": resp_fmt,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        headers = self._build_headers(key)

        actual = reserve
        status = "failed"
        reasoning_tokens = 0
        try:
            resp = self._send_chat_request(payload, headers, 30.0)
            choices = resp.get("choices") if isinstance(resp, dict) else None
            if not isinstance(choices, list) or not choices:
                raise DeepSeekError(f"{self.provider} 返回缺少 choices")
            choice0 = choices[0] if isinstance(choices[0], dict) else {}
            finish_reason = str(choice0.get("finish_reason") or "").strip().lower()
            raw_text = str((choice0.get("message") or {}).get("content") or "").strip()
            usage = resp.get("usage") or {}
            comp_details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
            if isinstance(comp_details, dict) and comp_details.get("reasoning_tokens") is not None:
                reasoning_tokens = int(comp_details["reasoning_tokens"] or 0)
            if "prompt_tokens" in usage and "completion_tokens" in usage:
                actual = _actual_cost(
                    usage["prompt_tokens"],
                    usage["completion_tokens"],
                    input_usd_per_m=self.input_usd_per_m,
                    output_usd_per_m=self.output_usd_per_m,
                )
            if not raw_text:
                if finish_reason == "length":
                    status = "truncated"
                    return None, True, reasoning_tokens
                raise DeepSeekError(f"{self.provider} 返回空文本")
            try:
                parsed = self._parse_json_content(raw_text)
            except json.JSONDecodeError:
                if finish_reason == "length":
                    status = "truncated"
                    return None, True, reasoning_tokens
                raise
            status = "ok"
            return parsed, False, reasoning_tokens
        except DeepSeekError:
            raise
        except urllib.error.HTTPError as error:
            # 任何 HTTP 4xx/5xx 均未返回有效补全结果，严禁幻影扣费
            actual = 0.0
            raise DeepSeekError(f"{self.provider} 请求失败 HTTP {error.code}") from None
        except urllib.error.URLError as error:
            actual = 0.0
            raise DeepSeekError(_format_url_error(self.provider, self.api_url, error)) from None
        except json.JSONDecodeError:
            raise DeepSeekError(f"{self.provider} 返回非合法 JSON") from None
        except Exception as error:
            if isinstance(error, (TimeoutError, ConnectionError, OSError)):
                actual = 0.0
            raise DeepSeekError(f"{self.provider} 调用异常：{type(error).__name__}") from None
        finally:
            with self._ledger_lock():
                ledger = self._read_ledger()
                ledger["reserved_usd"] = round(max(0.0, float(ledger["reserved_usd"]) - reserve), 6)
                ledger["spent_usd"] = round(max(0.0, float(ledger["spent_usd"]) + actual), 6)
                for row in reversed(ledger["requests"]):
                    if row.get("id") == req_id:
                        row["status"] = status
                        row["actual_usd"] = round(actual, 6)
                        break
                self._write_ledger(ledger)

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
        if not self.api_url:
            raise DeepSeekError(f"未配置 {self.provider} API URL")
        if not self.model:
            raise DeepSeekError(f"未配置 {self.provider} 模型名称")
        key = (self._key_provider() or "").strip()
        if self.requires_key and not key:
            raise DeepSeekError(f"未配置 {self.provider} API 密钥")

        eff_tokens = self.default_max_tokens if max_tokens is None else int(max_tokens)
        eff_tokens = min(MAX_OUTPUT_TOKENS, max(64, eff_tokens))

        parsed, truncated, reasoning_tokens = self._complete_json_attempt(
            system,
            prompt,
            key=key,
            max_tokens=eff_tokens,
            json_schema=json_schema,
            schema_name=schema_name,
            temperature_override=temperature_override,
        )
        if parsed is not None:
            return parsed

        last_tokens = eff_tokens
        if truncated and eff_tokens < MAX_OUTPUT_TOKENS:
            retry_tokens = min(MAX_OUTPUT_TOKENS, max(2560, eff_tokens * 2))
            last_tokens = retry_tokens
            parsed, truncated, r2 = self._complete_json_attempt(
                system,
                prompt,
                key=key,
                max_tokens=retry_tokens,
                json_schema=json_schema,
                schema_name=schema_name,
                temperature_override=temperature_override,
            )
            reasoning_tokens = r2 or reasoning_tokens
            if parsed is not None:
                return parsed

        raise DeepSeekError(
            f"{self.provider} 输出在 max_tokens={last_tokens} 处被截断（思考推理消耗 {reasoning_tokens} tokens），请调高单次最大输出 Tokens"
        )
