"""宿主运行环境安全哨兵与 TLS 端点 TOFU 指纹校验器。"""

from __future__ import annotations

import base64
import email.utils
import fnmatch
import hashlib
import json
import os
import socket
import ssl
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import ROOT, RUNTIME
from quant_system.secrets_store import app_data_dir

DEFAULT_PIN_STORE_PATH = RUNTIME / "tls_cert_pins.json"

_HARDENED_CIPHERS = (
    "ECDHE+AESGCM:ECDHE+CHACHA20:DHE+AESGCM:DHE+CHACHA20:"
    "!aNULL:!eNULL:!MD5:!RC4:!DES:!3DES:!SHA1"
)

_EXCHANGE_SECRET_ENV_NAMES = (
    "BINANCE_API_SECRET",
    "BYBIT_API_SECRET",
    "OKX_API_SECRET",
    "OKX_API_PASSPHRASE",
    "SCHWAB_CLIENT_SECRET",
    "SCHWAB_APP_SECRET",
    "IBKR_PASSWORD",
    "COINBASE_API_SECRET",
    "KRAKEN_API_SECRET",
)

_AUX_SECRET_ENV_NAMES = (
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "DASHSCOPE_API_KEY",
    "SILICONFLOW_API_KEY",
    "CUSTOM_LLM_API_KEY",
)

_SAFE_DOTENV_NAMES = {".env.example", ".env.sample", ".env.template"}

_SUSPICIOUS_ISSUER_TOKENS = (
    "self-signed",
    "self signed",
    "unknown",
    "mitm",
    "mitmproxy",
    "charles",
    "fiddler",
    "burp",
    "portswigger",
    "proxyman",
    "owasp",
    "zap",
    "httptoolkit",
    "http toolkit",
    "whistle",
    "reqable",
    "wireshark",
    "squid",
    "privoxy",
    "zscaler",
    "fortinet",
    "fortigate",
    "palo alto",
    "netskope",
    "kaspersky",
    "avast",
    "eset",
    "adguard",
    "mkcert",
    "minica",
    "step-ca",
    "snakeoil",
    "caddy local",
    "traefik default",
    "kubernetes ingress controller fake",
    "test ca",
    "local ca",
    "internal ca",
    "dummy",
    "invalid",
    "untrusted",
    "localhost",
    "rogue",
    "fake",
    "intercept",
    "debug proxy",
)

_WEAK_TLS_VERSIONS = frozenset({"sslv2", "sslv3", "tlsv1", "tlsv1.0", "tlsv1.1"})


def _format_x509_name(name_obj: Any) -> str:
    if name_obj is None:
        return ""
    if isinstance(name_obj, str):
        return name_obj.strip()
    if isinstance(name_obj, dict):
        parts = [f"{k}={v}" for k, v in sorted(name_obj.items()) if v]
        return ", ".join(parts)
    if isinstance(name_obj, (tuple, list)):
        parts: list[str] = []
        for rdn in name_obj:
            if isinstance(rdn, (tuple, list)):
                for item in rdn:
                    if isinstance(item, (tuple, list)) and len(item) >= 2:
                        parts.append(f"{item[0]}={item[1]}")
        return ", ".join(parts)
    return str(name_obj).strip()


def _parse_der_cert_metadata(der_bytes: bytes) -> tuple[str, str, str]:
    """从 DER 证书字节提取 (issuer, subject, not_after_utc)。"""
    if not der_bytes:
        return "", "", ""
    try:
        from cryptography import x509

        cert = x509.load_der_x509_certificate(der_bytes)
        issuer = cert.issuer.rfc4514_string()
        subject = cert.subject.rfc4514_string()
        not_after = getattr(cert, "not_valid_after_utc", None)
        if not_after is None:
            not_after = cert.not_valid_after.replace(tzinfo=timezone.utc)
        return issuer, subject, not_after.isoformat()
    except Exception:  # noqa: BLE001
        return "", "", ""


def _parse_cert_timestamp_utc(raw_ts: str) -> datetime | None:
    text = str(raw_ts or "").strip()
    if not text:
        return None
    iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        epoch_s = ssl.cert_time_to_seconds(text)
        return datetime.fromtimestamp(epoch_s, tz=timezone.utc)
    except ValueError:
        pass
    try:
        dt_mail = email.utils.parsedate_to_datetime(text)
        if dt_mail is not None:
            return (
                dt_mail.astimezone(timezone.utc)
                if dt_mail.tzinfo is not None
                else dt_mail.replace(tzinfo=timezone.utc)
            )
    except Exception:  # noqa: BLE001
        pass
    return None


def _check_cert_validity_and_protocol(
    *,
    not_after: str,
    tls_version: str,
    der_bytes: bytes = b"",
    now_utc: datetime | None = None,
) -> tuple[bool, bool, str]:
    """检查证书有效期窗口 (notBefore/notAfter) 与协商 TLS 版本 (强制 TLSv1.2+)。

    返回 (cert_expired_or_invalid_time, weak_tls_version, error_reason)。
    """
    cur = now_utc or datetime.now(timezone.utc)

    if der_bytes:
        try:
            from cryptography import x509

            cert = x509.load_der_x509_certificate(der_bytes)
            nb = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before.replace(
                tzinfo=timezone.utc
            )
            na = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(
                tzinfo=timezone.utc
            )
            if cur > na:
                return True, False, f"TLS 证书已过期 (notAfter={na.isoformat()})"
            if cur < nb:
                return True, False, f"TLS 证书尚未生效 (notBefore={nb.isoformat()})"
        except Exception:  # noqa: BLE001
            pass

    parsed_na = _parse_cert_timestamp_utc(not_after)
    if parsed_na is not None and cur > parsed_na:
        return True, False, f"TLS 证书已过期 (notAfter={parsed_na.isoformat()})"

    clean_ver = str(tls_version or "").strip()
    if clean_ver:
        low_ver = clean_ver.lower()
        if low_ver in _WEAK_TLS_VERSIONS or not low_ver.startswith(("tlsv1.2", "tlsv1.3")):
            return False, True, f"TLS 协议版本低于安全基线 TLSv1.2 ({clean_ver})"

    return False, False, ""


def _sanitize_pin_store(raw_pins: Any, cur_utc: datetime) -> tuple[dict[str, dict[str, Any]], bool]:
    """清洗 TOFU 指纹库中的损坏记录、空指纹记录与已过期的陈旧钉扎记录。"""
    if not isinstance(raw_pins, dict):
        return {}, bool(raw_pins is not None)
    cleaned: dict[str, dict[str, Any]] = {}
    dirty = False
    for key, entry in raw_pins.items():
        k_str = str(key or "").strip().lower()
        if not k_str or ":" not in k_str or not isinstance(entry, dict):
            dirty = True
            continue
        fp = str(entry.get("fingerprint_sha256") or "").strip().lower()
        if len(fp) != 64 or any(ch not in "0123456789abcdef" for ch in fp):
            dirty = True
            continue
        na_raw = str(entry.get("not_after") or "").strip()
        if na_raw:
            parsed_na = _parse_cert_timestamp_utc(na_raw)
            if parsed_na is not None and cur_utc > parsed_na:
                dirty = True
                continue
        cleaned[k_str] = dict(entry)
    return cleaned, dirty


def _is_suspicious_issuer(issuer: str, subject: str = "") -> bool:
    norm_issuer = " ".join(str(issuer or "").strip().lower().split())
    if len(norm_issuer) < 4:
        return True
    norm_subject = " ".join(str(subject or "").strip().lower().split())
    if norm_subject and norm_issuer == norm_subject:
        return True
    return any(tok in norm_issuer for tok in _SUSPICIOUS_ISSUER_TOKENS)


def _parse_host_port(host: str, port: int) -> tuple[str, int]:
    raw = str(host or "").strip()
    if "://" in raw:
        parsed = urllib.parse.urlparse(raw)
        clean_host = (parsed.hostname or "").strip()
        clean_port = parsed.port or int(port)
        return clean_host, clean_port
    if ":" in raw and not raw.startswith("["):
        h, _, p = raw.partition(":")
        if p.isdigit():
            return h.strip(), int(p)
    return raw.strip("[]"), int(port)


def _load_gitignore_lines(workspace_root: Path) -> list[str]:
    gi = workspace_root / ".gitignore"
    if not gi.is_file():
        return []
    try:
        return [
            ln.strip()
            for ln in gi.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
    except OSError:
        return []


def _is_gitignored(filename: str, patterns: list[str]) -> bool:
    for pat in patterns:
        clean = pat.lstrip("/").rstrip("/")
        if filename == clean or fnmatch.fnmatch(filename, clean):
            return True
    return False


def _is_plaintext_secret_filename(name: str) -> bool:
    low = name.lower()
    if low in _SAFE_DOTENV_NAMES:
        return False
    if low == ".env" or low.startswith(".env."):
        return True
    if low in {".deepseek-key", ".sec-user-agent"}:
        return True
    if "private" in low and (low.endswith(".key") or low.endswith(".pem")):
        return True
    if "secret" in low and low.endswith(".json"):
        return True
    return False


def _resolve_proxy_for_host(host: str, port: int, explicit_proxy: str | None) -> str:
    if explicit_proxy is not None:
        return str(explicit_proxy).strip()
    try:
        from quant_system.venues.base import _resolve_live_proxies

        proxies = _resolve_live_proxies(f"https://{host}:{port}")
        return str(proxies.get("https") or proxies.get("http") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _open_tcp_via_proxy_or_direct(
    host: str,
    port: int,
    *,
    timeout: float,
    proxy_url: str,
) -> tuple[socket.socket, bool]:
    clean_host = str(host or "").strip()
    if any(ch in clean_host for ch in ("\r", "\n", " ", "\t")):
        raise ValueError(f"非法主机名控制字符: {host!r}")
    if proxy_url:
        parsed = urllib.parse.urlparse(proxy_url)
        p_host = parsed.hostname or ""
        p_port = parsed.port or (8080 if parsed.scheme == "http" else 443)
        if p_host:
            sock: socket.socket | None = None
            try:
                sock = socket.create_connection((p_host, p_port), timeout=timeout)
                req_lines = [
                    f"CONNECT {clean_host}:{port} HTTP/1.1",
                    f"Host: {clean_host}:{port}",
                    "Proxy-Connection: Keep-Alive",
                ]
                if parsed.username is not None:
                    creds = f"{urllib.parse.unquote(parsed.username)}:{urllib.parse.unquote(parsed.password or '')}"
                    token = base64.b64encode(creds.encode("utf-8")).decode("ascii")
                    req_lines.append(f"Proxy-Authorization: Basic {token}")
                req_bytes = ("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii")
                sock.sendall(req_bytes)
                buf = b""
                while b"\r\n\r\n" not in buf and len(buf) < 8192:
                    chunk = sock.recv(1024)
                    if not chunk:
                        break
                    buf += chunk
                status_line = buf.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
                if " 200 " in status_line or status_line.startswith("HTTP/1.1 200") or status_line.startswith("HTTP/1.0 200"):
                    return sock, True
                sock.close()
                sock = None
            except OSError:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            except BaseException:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                raise
    return socket.create_connection((clean_host, port), timeout=timeout), False


class HostSecuritySentinel:
    """宿主系统、环境变量、OpenSSL 基线与 TLS/TOFU 安全哨兵。"""

    def __init__(self, *, pin_store_path: Path | str | None = None) -> None:
        self.pin_store_path = (
            Path(pin_store_path) if pin_store_path is not None else DEFAULT_PIN_STORE_PATH
        )

    @staticmethod
    def create_hardened_ssl_context(*, verify_cert: bool = True) -> ssl.SSLContext:
        """创建强制 TLS 1.2+、禁用压缩与弱密码套件的加固 SSLContext。"""
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.options |= getattr(ssl, "OP_NO_COMPRESSION", 0)
        try:
            ctx.set_ciphers(_HARDENED_CIPHERS)
        except ssl.SSLError:
            pass
        if verify_cert:
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.check_hostname = True
        else:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _probe_tls_peer(
        self,
        host: str,
        port: int,
        *,
        timeout: float,
        proxy_url: str,
    ) -> dict[str, Any]:
        verify_error = ""
        cert_verified = False
        via_proxy = False
        tls_version = ""
        cipher_name = ""
        der_bytes = b""
        issuer = ""
        subject = ""
        not_after = ""

        for verify in (True, False):
            ctx = self.create_hardened_ssl_context(verify_cert=verify)
            raw_sock, via_proxy = _open_tcp_via_proxy_or_direct(
                host,
                port,
                timeout=timeout,
                proxy_url=proxy_url,
            )
            try:
                with ctx.wrap_socket(raw_sock, server_hostname=host) as ssock:
                    der_bytes = ssock.getpeercert(binary_form=True) or b""
                    peer_dict = ssock.getpeercert(binary_form=False) or {}
                    tls_version = str(ssock.version() or "")
                    cipher_info = ssock.cipher()
                    cipher_name = str(cipher_info[0]) if cipher_info else ""
                    if verify:
                        cert_verified = True
                    der_issuer, der_subject, der_not_after = _parse_der_cert_metadata(der_bytes)
                    issuer = der_issuer or _format_x509_name(peer_dict.get("issuer"))
                    subject = der_subject or _format_x509_name(peer_dict.get("subject"))
                    not_after = der_not_after or str(peer_dict.get("notAfter") or "")
                    break
            except ssl.SSLError as err:
                verify_error = str(err)
                try:
                    raw_sock.close()
                except OSError:
                    pass
                if not verify:
                    raise
            except BaseException:
                try:
                    raw_sock.close()
                except OSError:
                    pass
                raise

        return {
            "der_bytes": der_bytes,
            "issuer": issuer,
            "subject": subject,
            "not_after": not_after,
            "tls_version": tls_version,
            "cipher": cipher_name,
            "cert_verified": cert_verified,
            "verify_error": verify_error,
            "via_proxy": via_proxy,
        }

    def inspect_tls_endpoint(
        self,
        host: str,
        port: int = 443,
        *,
        timeout: float = 4.0,
        pin_store_path: Path | str | None = None,
        proxy_url: str | None = None,
        cert_fetcher: Callable[[str, int, float], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """探测 TLS 端点证书指纹与签发机构，执行 TOFU 锁定并检测疑似中间人劫持。"""
        clean_host, clean_port = _parse_host_port(host, port)
        store_path = Path(pin_store_path) if pin_store_path is not None else self.pin_store_path
        lock_path = store_path.with_name(f"{store_path.name}.lock")
        endpoint_key = f"{clean_host.lower()}:{clean_port}"
        resolved_proxy = _resolve_proxy_for_host(clean_host, clean_port, proxy_url)

        try:
            if cert_fetcher is not None:
                probe = cert_fetcher(clean_host, clean_port, float(timeout))
            else:
                probe = self._probe_tls_peer(
                    clean_host,
                    clean_port,
                    timeout=float(timeout),
                    proxy_url=resolved_proxy,
                )
        except Exception as err:  # noqa: BLE001
            return {
                "ok": False,
                "host": clean_host,
                "port": clean_port,
                "connected": False,
                "tls_version": "",
                "cipher": "",
                "fingerprint_sha256": "",
                "issuer": "",
                "subject": "",
                "cert_verified": False,
                "self_signed": False,
                "tofu_status": "connection_failed",
                "pin_changed": False,
                "issuer_changed": False,
                "previous_fingerprint": "",
                "previous_issuer": "",
                "mitm_suspected": False,
                "warning": f"TLS 握手探测失败: {err}",
                "error": str(err),
            }

        der_bytes = bytes(probe.get("der_bytes") or b"")
        fp = str(probe.get("fingerprint_sha256") or "").strip().lower()
        if not fp and der_bytes:
            fp = hashlib.sha256(der_bytes).hexdigest()

        der_issuer, der_subject, der_not_after = _parse_der_cert_metadata(der_bytes)
        issuer = str(probe.get("issuer") or der_issuer or "").strip()
        subject = str(probe.get("subject") or der_subject or "").strip()
        not_after = str(probe.get("not_after") or der_not_after or "").strip()
        tls_version = str(probe.get("tls_version") or "").strip()
        cipher_name = str(probe.get("cipher") or "").strip()
        cert_verified = bool(probe.get("cert_verified", False))
        verify_error = str(probe.get("verify_error") or "").strip()
        self_signed = bool(
            probe.get("self_signed")
            if "self_signed" in probe
            else (bool(issuer) and bool(subject) and issuer == subject)
        )

        cur_utc = datetime.now(timezone.utc)
        now_iso = cur_utc.isoformat()
        cert_expired, weak_tls, validity_err = _check_cert_validity_and_protocol(
            not_after=not_after,
            tls_version=tls_version,
            der_bytes=der_bytes,
            now_utc=cur_utc,
        )
        if cert_expired or weak_tls or not fp:
            cert_verified = False
            if validity_err:
                verify_error = f"{verify_error}; {validity_err}" if verify_error else validity_err
            elif not fp:
                verify_error = verify_error or "未能提取有效的对端证书 SHA-256 指纹"

        pin_changed = False
        issuer_changed = False
        mitm_suspected = False
        prev_fp = ""
        prev_issuer = ""
        warning_msg = ""

        with FileLock(lock_path):
            loaded = safe_read_json(store_path, default={}, backup_corrupt=True) if store_path.is_file() else {}
            pins, pins_dirty = _sanitize_pin_store(loaded, cur_utc)

            existing = pins.get(endpoint_key)
            if cert_expired or weak_tls:
                mitm_suspected = True
                tofu_status = "cert_expired" if cert_expired else "weak_tls_protocol"
                warning_msg = f"{endpoint_key} TLS 安全基线校验未通过: {validity_err}"
                if endpoint_key in pins and cert_expired:
                    pins.pop(endpoint_key, None)
                    pins_dirty = True
                if pins_dirty and store_path.is_file():
                    atomic_write_json(store_path, pins)
            elif not isinstance(existing, dict):
                if (
                    (not cert_verified)
                    or (not fp)
                    or self_signed
                    or _is_suspicious_issuer(issuer, subject)
                ):
                    mitm_suspected = True
                    tofu_status = "untrusted_first_use"
                    warning_msg = (
                        f"首次连接 {endpoint_key} 证书未通过信任校验或为可疑/自签名 CA ({issuer or '未知'})，"
                        "拒绝 TOFU 锁定，疑似中间人劫持"
                    )
                    if pins_dirty and store_path.is_file():
                        atomic_write_json(store_path, pins)
                else:
                    tofu_status = "trusted_first_use"
                    pins[endpoint_key] = {
                        "fingerprint_sha256": fp,
                        "issuer": issuer,
                        "subject": subject,
                        "not_after": not_after,
                        "first_seen_utc": now_iso,
                        "last_seen_utc": now_iso,
                    }
                    atomic_write_json(store_path, pins)
            else:
                prev_fp = str(existing.get("fingerprint_sha256") or "")
                prev_issuer = str(existing.get("issuer") or "")
                if fp == prev_fp and fp:
                    tofu_status = "matched"
                    if (not cert_verified) or self_signed or _is_suspicious_issuer(issuer, subject):
                        mitm_suspected = True
                        warning_msg = (
                            f"{endpoint_key} 证书未通过本地信任链或签发者安全校验: "
                            f"{verify_error or issuer}"
                        )
                        if pins_dirty and store_path.is_file():
                            atomic_write_json(store_path, pins)
                    else:
                        existing["last_seen_utc"] = now_iso
                        if not_after:
                            existing["not_after"] = not_after
                        atomic_write_json(store_path, pins)
                else:
                    pin_changed = True
                    issuer_changed = issuer != prev_issuer
                    if (
                        (not cert_verified)
                        or (not fp)
                        or self_signed
                        or _is_suspicious_issuer(issuer, subject)
                    ):
                        mitm_suspected = True
                        tofu_status = "mitm_suspected"
                        warning_msg = (
                            f"TOFU 证书指纹告警：{endpoint_key} 签发机构由 [{prev_issuer}] "
                            f"突变为 [{issuer or '未知自签名'}]，疑似 SSL 中间人劫持！"
                        )
                        if pins_dirty and store_path.is_file():
                            atomic_write_json(store_path, pins)
                    else:
                        tofu_status = "rotated"
                        existing["fingerprint_sha256"] = fp
                        existing["issuer"] = issuer
                        existing["subject"] = subject
                        existing["not_after"] = not_after
                        existing["last_seen_utc"] = now_iso
                        atomic_write_json(store_path, pins)
                        warning_msg = f"{endpoint_key} 证书发生正常轮换（受信任签发机构 {issuer}）"

        return {
            "ok": not mitm_suspected,
            "host": clean_host,
            "port": clean_port,
            "connected": True,
            "tls_version": tls_version,
            "cipher": cipher_name,
            "fingerprint_sha256": fp,
            "issuer": issuer,
            "subject": subject,
            "not_after": not_after,
            "cert_expired": cert_expired,
            "cert_verified": cert_verified,
            "self_signed": self_signed,
            "tofu_status": tofu_status,
            "pin_changed": pin_changed,
            "issuer_changed": issuer_changed,
            "previous_fingerprint": prev_fp,
            "previous_issuer": prev_issuer,
            "mitm_suspected": mitm_suspected,
            "warning": warning_msg,
            "error": verify_error if mitm_suspected else "",
        }

    def inspect_host_posture(
        self,
        *,
        workspace_root: Path | str | None = None,
        secrets_dir: Path | str | None = None,
        check_network_clock: bool = False,
        network_time_fetcher: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        """执行宿主工作区明文泄露、环境变量私钥、OpenSSL 基线与时钟健康巡检。"""
        root_dir = Path(workspace_root) if workspace_root is not None else ROOT
        vault_dir = Path(secrets_dir) if secrets_dir is not None else app_data_dir()

        score = 100
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        has_critical = False

        # 1. 工作区根目录高危明文敏感文件巡检
        gitignore_patterns = _load_gitignore_lines(root_dir)
        plaintext_files: list[str] = []
        unignored_files: list[str] = []
        if root_dir.is_dir():
            for child in sorted(root_dir.iterdir(), key=lambda p: p.name.lower()):
                if not child.is_file():
                    continue
                if _is_plaintext_secret_filename(child.name):
                    plaintext_files.append(child.name)
                    if not _is_gitignored(child.name, gitignore_patterns):
                        unignored_files.append(child.name)

        if plaintext_files:
            penalty = min(45, 25 + 10 * (len(plaintext_files) - 1))
            if unignored_files:
                penalty = min(50, penalty + 5)
            score -= penalty
            has_critical = True
            msg = (
                f"工作区根目录存在高危明文敏感文件: {', '.join(plaintext_files)}"
                + (f"（其中 {', '.join(unignored_files)} 未被 .gitignore 忽略）" if unignored_files else "")
                + "；请立即迁入加密金库并清理明文文件"
            )
            warnings.append(msg)
            checks.append(
                {
                    "name": "workspace_plaintext_secrets",
                    "status": "fail",
                    "penalty": penalty,
                    "detail": msg,
                    "files": plaintext_files,
                }
            )
        else:
            checks.append(
                {
                    "name": "workspace_plaintext_secrets",
                    "status": "pass",
                    "penalty": 0,
                    "detail": "工作区根目录未发现明文 .env / 私钥 / secret 文件",
                    "files": [],
                }
            )

        # 2. 进程环境变量明文私钥巡检
        exposed_exchange_vars: list[str] = []
        exposed_aux_vars: list[str] = []
        known_exchange_set = set(_EXCHANGE_SECRET_ENV_NAMES)
        known_aux_set = set(_AUX_SECRET_ENV_NAMES)

        for env_key, env_val in sorted(os.environ.items()):
            if not str(env_val or "").strip():
                continue
            upper_key = env_key.upper()
            if upper_key in known_exchange_set or upper_key.endswith(
                ("_API_SECRET", "_PRIVATE_KEY", "_PASSPHRASE")
            ):
                exposed_exchange_vars.append(env_key)
            elif upper_key in known_aux_set:
                exposed_aux_vars.append(env_key)

        if exposed_exchange_vars:
            penalty = 15
            score -= penalty
            msg = (
                f"当前进程环境变量暴露了明文交易所私钥 ({', '.join(exposed_exchange_vars)})："
                "建议迁入金库后清除明文环境变量"
            )
            warnings.append(msg)
            checks.append(
                {
                    "name": "env_plaintext_secrets",
                    "status": "warn",
                    "penalty": penalty,
                    "detail": msg,
                    "vars": exposed_exchange_vars,
                }
            )
        elif exposed_aux_vars:
            penalty = 5
            score -= penalty
            msg = (
                f"当前进程环境变量存在明文接口密钥 ({', '.join(exposed_aux_vars)})："
                "建议迁入金库后清除明文环境变量"
            )
            warnings.append(msg)
            checks.append(
                {
                    "name": "env_plaintext_secrets",
                    "status": "warn",
                    "penalty": penalty,
                    "detail": msg,
                    "vars": exposed_aux_vars,
                }
            )
        else:
            checks.append(
                {
                    "name": "env_plaintext_secrets",
                    "status": "pass",
                    "penalty": 0,
                    "detail": "进程环境变量未暴露明文交易所私钥",
                    "vars": [],
                }
            )

        # 3. TLS / OpenSSL 安全基线巡检
        openssl_str = str(getattr(ssl, "OPENSSL_VERSION", ""))
        ver_info = getattr(ssl, "OPENSSL_VERSION_INFO", (0, 0, 0, 0, 0))
        has_tls12 = hasattr(ssl, "TLSVersion") and hasattr(ssl.TLSVersion, "TLSv1_2")
        is_libressl = "libressl" in openssl_str.lower()
        openssl_ok = has_tls12 and (
            (not is_libressl and tuple(ver_info[:3]) >= (1, 1, 1))
            or (is_libressl and tuple(ver_info[:3]) >= (3, 0, 0))
        )
        if not openssl_ok:
            penalty = 25
            score -= penalty
            has_critical = True
            msg = f"TLS OpenSSL 基线过低或不支持 TLSv1.2+: {openssl_str}"
            warnings.append(msg)
            checks.append(
                {
                    "name": "tls_openssl_baseline",
                    "status": "fail",
                    "penalty": penalty,
                    "detail": msg,
                    "openssl_version": openssl_str,
                }
            )
        else:
            checks.append(
                {
                    "name": "tls_openssl_baseline",
                    "status": "pass",
                    "penalty": 0,
                    "detail": f"TLS OpenSSL 基线安全: {openssl_str}",
                    "openssl_version": openssl_str,
                }
            )

        # 4. 加密金库目录卫生检查
        vault_plain_leaks: list[str] = []
        if vault_dir.is_dir():
            for item in vault_dir.iterdir():
                if item.is_file() and _is_plaintext_secret_filename(item.name):
                    vault_plain_leaks.append(item.name)
        if vault_plain_leaks:
            penalty = 15
            score -= penalty
            msg = f"金库目录存在非加密明文敏感文件: {', '.join(vault_plain_leaks)}"
            warnings.append(msg)
            checks.append(
                {
                    "name": "secrets_vault_hygiene",
                    "status": "warn",
                    "penalty": penalty,
                    "detail": msg,
                }
            )
        else:
            checks.append(
                {
                    "name": "secrets_vault_hygiene",
                    "status": "pass",
                    "penalty": 0,
                    "detail": f"金库目录状态正常: {vault_dir}",
                }
            )

        # 5. 可选网络/本地时钟健康度比对
        if check_network_clock:
            try:
                local_before = time.time()
                if network_time_fetcher is not None:
                    net_ts = float(network_time_fetcher())
                else:
                    req = urllib.request.Request("https://api.binance.com/api/v3/time", method="GET")
                    ctx = self.create_hardened_ssl_context(verify_cert=True)
                    with urllib.request.urlopen(req, timeout=3.0, context=ctx) as resp:
                        raw_body = resp.read(4096)
                        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                        if isinstance(data, dict) and data.get("serverTime"):
                            net_ts = float(data["serverTime"]) / 1000.0
                        else:
                            date_hdr = resp.headers.get("Date")
                            parsed_dt = email.utils.parsedate_to_datetime(date_hdr) if date_hdr else None
                            net_ts = parsed_dt.timestamp() if parsed_dt is not None else local_before
                local_after = time.time()
                local_mid = 0.5 * (local_before + local_after)
                drift_ms = abs(local_mid - net_ts) * 1000.0
                if drift_ms > 3000.0:
                    penalty = 15
                    score -= penalty
                    msg = f"本机系统时钟与网络时间偏差过大 ({drift_ms:.0f} ms > 3000 ms)，可能影响 HMAC 签名"
                    warnings.append(msg)
                    checks.append(
                        {
                            "name": "network_clock_health",
                            "status": "warn",
                            "penalty": penalty,
                            "detail": msg,
                            "drift_ms": round(drift_ms, 2),
                        }
                    )
                else:
                    checks.append(
                        {
                            "name": "network_clock_health",
                            "status": "pass",
                            "penalty": 0,
                            "detail": f"本机时钟偏差正常 ({drift_ms:.1f} ms)",
                            "drift_ms": round(drift_ms, 2),
                        }
                    )
            except Exception as err:  # noqa: BLE001
                checks.append(
                    {
                        "name": "network_clock_health",
                        "status": "skip",
                        "penalty": 0,
                        "detail": f"网络授时探测跳过（网络不可达或超时）: {err}",
                    }
                )

        score = max(0, min(100, int(score)))
        if score >= 90:
            grade = "A"
        elif score >= 75:
            grade = "B"
        elif score >= 60:
            grade = "C"
        else:
            grade = "D"

        passed_live_baseline = bool(score >= 80 and not has_critical)

        return {
            "ok": True,
            "score": score,
            "grade": grade,
            "passed_live_baseline": passed_live_baseline,
            "checks": checks,
            "warnings": warnings,
        }
