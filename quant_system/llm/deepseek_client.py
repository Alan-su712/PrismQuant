"""DeepSeek API 客户端：本地费用台账、文件锁、$10 预算硬上限。"""

from __future__ import annotations

import json
import math
import os
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from quant_system.paths import LLM_LOCK_PATH, LLM_USAGE_PATH
from quant_system.secrets_store import get_secret

DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
MODEL_NAME = "deepseek-flash"
DEFAULT_CAP_USD = 10.0
INPUT_USD_PER_MILLION = 0.30
OUTPUT_USD_PER_MILLION = 1.20
MAX_OUTPUT_TOKENS = 4096
DEFAULT_JSON_MAX_TOKENS = 2048
_MEM_LOCK = threading.RLock()


class DeepSeekError(RuntimeError):
    """DeepSeek 调用、鉴权、预算超限或格式错误。"""


def api_key() -> str:
    return get_secret("deepseek_api_key", env_var="DEEPSEEK_API_KEY")


def _estimate_reserve(prompt: str, max_tokens: int) -> float:
    input_tokens = max(256, len(prompt.encode("utf-8")) * 4)
    output_tokens = max(1, int(max_tokens))
    return 2.0 * (
        input_tokens * INPUT_USD_PER_MILLION + output_tokens * OUTPUT_USD_PER_MILLION
    ) / 1_000_000.0


def _actual_cost(prompt_tokens: int, completion_tokens: int) -> float:
    return (
        max(0, int(prompt_tokens)) * INPUT_USD_PER_MILLION
        + max(0, int(completion_tokens)) * OUTPUT_USD_PER_MILLION
    ) / 1_000_000.0


def _default_http_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


class DeepSeekClient:
    """带原子费用台账和跨进程锁的 DeepSeek 客户端。"""

    def __init__(
        self,
        *,
        usage_path: Path | None = None,
        lock_path: Path | None = None,
        cap_usd: float = DEFAULT_CAP_USD,
        key_provider: Callable[[], str] | None = None,
        http_post: Callable[[str, dict[str, str], bytes, float], dict] | None = None,
    ) -> None:
        self.usage_path = Path(usage_path or LLM_USAGE_PATH)
        self.lock_path = Path(lock_path or LLM_LOCK_PATH)
        self.cap_usd = float(cap_usd)
        self._key_provider = key_provider or api_key
        self._http_post = http_post or _default_http_post

    @contextmanager
    def _ledger_lock(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with _MEM_LOCK, self.lock_path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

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
        return data

    def _write_ledger(self, data: dict) -> None:
        self.usage_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.usage_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.usage_path)

    def usage_summary(self) -> dict:
        try:
            with self._ledger_lock():
                data = self._read_ledger()
        except DeepSeekError as error:
            return {"cap_usd": self.cap_usd, "spent_usd": None, "remaining_usd": None, "error": str(error)}
        cap = min(self.cap_usd, float(data["cap_usd"]))
        spent = float(data["spent_usd"])
        reserved = float(data["reserved_usd"])
        return {
            "cap_usd": cap,
            "spent_usd": round(spent, 6),
            "reserved_usd": round(reserved, 6),
            "remaining_usd": round(max(0.0, cap - spent - reserved), 6),
            "configured": bool(self._key_provider()),
        }

    def complete_json(self, system: str, prompt: str, *, max_tokens: int = DEFAULT_JSON_MAX_TOKENS) -> dict:
        key = self._key_provider().strip()
        if not key:
            raise DeepSeekError("未配置 DeepSeek API 密钥")
        max_tokens = min(MAX_OUTPUT_TOKENS, max(64, int(max_tokens)))
        reserve = _estimate_reserve(prompt + system, max_tokens)
        req_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")

        with self._ledger_lock():
            ledger = self._read_ledger()
            cap = min(self.cap_usd, float(ledger["cap_usd"]))
            spent = float(ledger["spent_usd"])
            reserved = float(ledger["reserved_usd"])
            if spent + reserved + reserve > cap:
                raise DeepSeekError(f"DeepSeek 费用已达上限 ${cap:.2f}，拒绝发起调用")
            ledger["reserved_usd"] = round(reserved + reserve, 6)
            ledger["requests"].append({
                "id": req_id,
                "at": datetime.now(timezone.utc).isoformat(),
                "model": MODEL_NAME,
                "status": "reserved",
                "reserved_usd": round(reserve, 6),
                "actual_usd": 0.0,
            })
            ledger["requests"] = ledger["requests"][-200:]
            self._write_ledger(ledger)

        payload = {
            "model": MODEL_NAME,
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        actual = reserve
        status = "failed"
        raw_text = ""
        try:
            resp = self._http_post(DEEPSEEK_API_URL, headers, body, 30.0)
            choices = resp.get("choices") if isinstance(resp, dict) else None
            if not isinstance(choices, list) or not choices:
                raise DeepSeekError("DeepSeek 返回缺少 choices")
            raw_text = str((choices[0].get("message") or {}).get("content") or "").strip()
            usage = resp.get("usage") or {}
            if "prompt_tokens" in usage and "completion_tokens" in usage:
                actual = _actual_cost(usage["prompt_tokens"], usage["completion_tokens"])
            if not raw_text:
                raise DeepSeekError("DeepSeek 返回空文本")
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise DeepSeekError("DeepSeek 返回 JSON 不是对象")
            status = "ok"
            return parsed
        except DeepSeekError:
            raise
        except urllib.error.HTTPError as error:
            # 401/403/429/5xx 等服务端拒绝：未产生模型计费，归还预留额度
            if error.code in {401, 403, 408, 429} or error.code >= 500:
                actual = 0.0
            raise DeepSeekError(f"DeepSeek 请求失败 HTTP {error.code}") from None
        except urllib.error.URLError:
            actual = 0.0
            raise DeepSeekError("DeepSeek 网络连接失败") from None
        except json.JSONDecodeError:
            raise DeepSeekError("DeepSeek 返回非合法 JSON") from None
        except Exception as error:
            if isinstance(error, (TimeoutError, ConnectionError, OSError)):
                actual = 0.0
            raise DeepSeekError(f"DeepSeek 调用异常：{type(error).__name__}") from None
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
