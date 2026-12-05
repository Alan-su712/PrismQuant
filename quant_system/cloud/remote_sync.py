"""本地 Control Plane 与云端同机房 Execution Plane 之间的 HMAC 签名防重放控制信封。

设计原则：
1. 云端执行节点仅监听 WireGuard / Tailscale / SSH 私有隧道，严禁裸露公网端口；
2. 所有配置推送、紧急 KILL 指令与遥测拉取均须携带共享密钥 HMAC-SHA256 签名 + 时间戳 + 随机 nonce；
3. 超过 max_skew_s（默认 30 秒）或重复 nonce 一律 Fail-Closed 拒收。
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse


class SignedControlChannel:
    """本地开发控制面 <-> 云端同机房执行面的零依赖签名信封认证器。"""

    def __init__(self, shared_secret: str | bytes, *, max_skew_s: float = 30.0) -> None:
        raw = shared_secret.encode("utf-8") if isinstance(shared_secret, str) else bytes(shared_secret)
        if len(raw) < 16:
            raise ValueError("shared_secret must be at least 16 bytes")
        self._key = hashlib.sha256(b"PRISMQUANT_REMOTE_CTRL_V1|" + raw).digest()
        self.max_skew_s = max(1.0, float(max_skew_s))
        self._seen_nonces: dict[str, float] = {}

    def _canonical_body(self, *, command: str, payload: dict[str, Any], ts_ms: int, nonce: str) -> bytes:
        obj = {"v": 1, "command": command, "payload": payload, "ts_ms": int(ts_ms), "nonce": nonce}
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def sign(self, command: str, payload: dict[str, Any] | None = None, *, now_ms: int | None = None) -> dict[str, Any]:
        ts_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        nonce = secrets.token_hex(12)
        body_dict = dict(payload or {})
        body_bytes = self._canonical_body(command=command, payload=body_dict, ts_ms=ts_ms, nonce=nonce)
        sig = hmac.new(self._key, body_bytes, hashlib.sha256).hexdigest()
        return {
            "v": 1,
            "command": str(command),
            "payload": body_dict,
            "ts_ms": ts_ms,
            "nonce": nonce,
            "hmac_sha256": sig,
        }

    def verify(self, envelope: dict[str, Any], *, now_ms: int | None = None) -> tuple[bool, str]:
        if not isinstance(envelope, dict):
            return (False, "envelope_not_dict")
        cmd = str(envelope.get("command") or "")
        payload = envelope.get("payload")
        ts_ms = envelope.get("ts_ms")
        nonce = str(envelope.get("nonce") or "")
        sig = str(envelope.get("hmac_sha256") or "")
        if not cmd or not isinstance(payload, dict) or not isinstance(ts_ms, int) or len(nonce) < 8 or len(sig) != 64:
            return (False, "malformed_envelope")

        cur_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        skew_s = abs(cur_ms - ts_ms) / 1000.0
        if skew_s > self.max_skew_s:
            return (False, f"timestamp_skew_exceeded({skew_s:.1f}s>{self.max_skew_s:.1f}s)")

        # Prune expired nonces before replay check
        cutoff = cur_ms / 1000.0 - self.max_skew_s * 2.0
        for old_n in [k for k, t in self._seen_nonces.items() if t < cutoff]:
            self._seen_nonces.pop(old_n, None)
        if nonce in self._seen_nonces:
            return (False, "replay_nonce_detected")

        expected = hmac.new(
            self._key,
            self._canonical_body(command=cmd, payload=payload, ts_ms=ts_ms, nonce=nonce),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return (False, "invalid_hmac_signature")

        self._seen_nonces[nonce] = cur_ms / 1000.0
        return (True, "ok")


_CLOUD_METADATA_HOSTS: frozenset[str] = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata",
    "100.100.100.200",
})


def _is_private_or_tunnel_host(host: str) -> bool:
    h = host.strip().lower().strip("[]")
    if h in {"localhost", "127.0.0.1", "::1"} or h.endswith(".ts.net") or h.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_link_local:
            return False
        return bool(ip.is_loopback or ip.is_private)
    except ValueError:
        return False


def validate_cloud_endpoint_url(raw_url: str) -> tuple[bool, str]:
    """校验云端执行节点 URL：阻止云元数据 SSRF，公网强制 HTTPS，私有隧道/回环放行 HTTP/HTTPS。"""
    txt = str(raw_url or "").strip()
    if not txt:
        return (True, "")
    parsed = urlparse(txt)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in {"http", "https"} or not host:
        return (False, "云端节点地址必须以 http:// 或 https:// 开头且包含有效主机名")
    if host in _CLOUD_METADATA_HOSTS:
        return (False, f"安全拦截：禁止指向云元数据地址 {host}")
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return (False, f"安全拦截：禁止指向链路本地或无效地址 {host}")
    except ValueError:
        pass
    if scheme == "http" and not _is_private_or_tunnel_host(host):
        return (False, "安全要求：公网地址必须使用 https://（仅本机 SSH 隧道 / 私有内网 / Tailscale 允许 http://）")
    return (True, "")


def send_signed_command(
    endpoint_url: str,
    shared_secret: str | bytes,
    command: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout_s: float = 6.0,
) -> dict[str, Any]:
    """向云端同机房执行节点发送 HMAC-SHA256 签名控制信封并测算真实往返耗时。"""
    ok_url, url_err = validate_cloud_endpoint_url(endpoint_url)
    if not ok_url or not str(endpoint_url or "").strip():
        raise ValueError(url_err or "请先配置云端执行节点地址 (URL)")
    chan = SignedControlChannel(shared_secret)
    envelope = chan.sign(command, payload or {})
    base = str(endpoint_url).rstrip("/")
    target = base if base.endswith("/control") else f"{base}/control"
    body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        target,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-PrismQuant-Control-V": "1",
        },
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=max(1.0, float(timeout_s))) as resp:
            rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            raw_txt = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw_txt) if raw_txt.strip() else {}
            except ValueError:
                parsed = {"raw": raw_txt[:400]}
            return {
                "ok": True,
                "status_code": int(resp.status),
                "rtt_ms": rtt_ms,
                "command": command,
                "nonce": envelope["nonce"],
                "response": parsed,
            }
    except urllib.error.HTTPError as err:
        rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        err_body = ""
        try:
            err_body = err.read().decode("utf-8", errors="replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": False,
            "status_code": int(err.code),
            "rtt_ms": rtt_ms,
            "command": command,
            "error": f"HTTP {err.code}: {err_body or err.reason}",
        }
    except Exception as err:  # noqa: BLE001
        rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": False,
            "status_code": 0,
            "rtt_ms": rtt_ms,
            "command": command,
            "error": f"{type(err).__name__}: {err}",
        }
