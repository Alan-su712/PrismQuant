"""PrismQuant release-manifest signing and verification (Ed25519 / RFC 8032).

Why this module exists
----------------------
The in-app updater (``quant_system.github_updater.apply_github_update``) only
pulls from an explicitly configured ``owner/repo`` over an https URL; it no
longer trusts the local ``git origin``.  That stops *local* redirection, but it
does not prove that the bytes pulled from a (compromised or typosquatted)
upstream repository are a release we actually signed.

This module closes that gap with a tiny, audit-able release manifest:

* manifests are canonical JSON (sorted keys, no whitespace) so the signed bytes
  are unambiguous;
* they record the release version, the target ``git_sha`` and the SHA-256 of
  every published artifact;
* the canonical bytes are signed with Ed25519 and checked against a pinned set
  of public keys shipped in ``release_keys.json`` (or supplied with
  ``--keys`` for rotations).

The Ed25519 implementation is pure Python on purpose: verifying a release must
not require extra runtime dependencies (the project's runtime policy is the
standard library plus NumPy/SciPy only).  Signing is a maintainer-only offline
step, see ``scripts/sign_release_manifest.py`` and ``docs/RELEASE_SIGNING.md``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

MANIFEST_SCHEMA_VERSION = 1
TRUSTED_KEYS_SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 256 * 1024
MAX_SIGNATURE_BYTES = 8 * 1024
PROJECT_NAME = "PrismQuant"

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

# ---------------------------------------------------------------------------
# Ed25519 (RFC 8032), pure Python
# ---------------------------------------------------------------------------

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493  # group order
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)
_B_BYTES = bytes.fromhex(
    "5866666666666666666666666666666666666666666666666666666666666666"
)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * _inv(_D * y * y + 1) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point_add(p: tuple[int, int] | None, q: tuple[int, int] | None) -> tuple[int, int] | None:
    if p is None:
        return q
    if q is None:
        return p
    x1, y1 = p
    x2, y2 = q
    denom = _D * x1 * x2 % _P * y1 % _P * y2 % _P
    x3 = (x1 * y2 + x2 * y1) % _P * _inv((1 + denom) % _P) % _P
    y3 = (y1 * y2 + x1 * x2) % _P * _inv((1 - denom) % _P) % _P
    return (x3, y3)


def _point_mul(scalar: int, point: tuple[int, int] | None) -> tuple[int, int] | None:
    if point is None:
        return None
    result: tuple[int, int] | None = None
    addend: tuple[int, int] | None = point
    while scalar > 0:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        scalar >>= 1
    return result


def _point_compress(point: tuple[int, int] | None) -> bytes:
    if point is None:
        return b"\x00" * 32
    x, y = point
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _point_decompress(data: bytes) -> tuple[int, int] | None:
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y)


_BASE = _point_decompress(_B_BYTES)
if _BASE is None:  # pragma: no cover - constant-time invariant guard
    raise RuntimeError("Ed25519 base point failed to decode")


def ed25519_public_key(seed: bytes) -> bytes:
    """Derive the 32-byte public key from a 32-byte RFC 8032 seed."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    digest = _sha512(seed)
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return _point_compress(_point_mul(scalar, _BASE))


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    """Sign ``message`` with a 32-byte RFC 8032 seed, returning 64 bytes."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    digest = _sha512(seed)
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    nonce = int.from_bytes(_sha512(digest[32:] + message), "little") % _L
    r_point = _point_mul(nonce, _BASE)
    r_bytes = _point_compress(r_point)
    public = ed25519_public_key(seed)
    challenge = int.from_bytes(_sha512(r_bytes + public + message), "little") % _L
    s = (nonce + challenge * scalar) % _L
    return r_bytes + s.to_bytes(32, "little")


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify an RFC 8032 Ed25519 signature; returns False on malformed input."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a_point = _point_decompress(public_key)
    r_point = _point_decompress(signature[:32])
    if a_point is None or r_point is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    challenge = int.from_bytes(
        _sha512(signature[:32] + public_key + message), "little"
    ) % _L
    left = _point_mul(s, _BASE)
    right = _point_add(r_point, _point_mul(challenge, a_point))
    return left == right


def generate_keypair(*, seed: bytes | None = None) -> tuple[str, str]:
    """Return ``(seed_hex, public_key_b64)`` for a new release signing key."""
    seed_bytes = seed if seed is not None else hashlib.sha256(
        b"prismquant-release-key-" + str(time.time_ns()).encode()
    ).digest()
    if len(seed_bytes) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    return (seed_bytes.hex(), base64.b64encode(ed25519_public_key(seed_bytes)).decode("ascii"))


# ---------------------------------------------------------------------------
# Manifest construction / hashing
# ---------------------------------------------------------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json_bytes(obj: Any) -> bytes:
    """Canonical JSON used as signed bytes (sorted keys, no whitespace)."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_release_manifest(
    *,
    version: str,
    git_sha: str,
    key_id: str,
    artifacts: Mapping[str, str] | None = None,
    released_at_utc: str | None = None,
    artifact_paths: list[str | Path] | None = None,
    artifacts_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Build an unsigned canonical manifest dict for ``version``.

    ``artifacts`` maps a repository-relative artifact path to its SHA-256.
    Alternatively pass ``artifact_paths`` (absolute or ``artifacts_dir``
    relative files) and the hashes are computed here.
    """
    version = str(version or "").strip()
    if not version:
        raise ValueError("version is required")
    git_sha = str(git_sha or "").strip().lower()
    if not _GIT_SHA_RE.match(git_sha):
        raise ValueError("git_sha must be a 40-character lowercase hex commit id")
    key_id = str(key_id or "").strip()
    if not key_id:
        raise ValueError("key_id is required")

    resolved: dict[str, str] = {}
    for rel, digest in (artifacts or {}).items():
        rel = str(rel).strip()
        digest = str(digest).strip().lower()
        if not rel:
            raise ValueError("artifact path must be non-empty")
        if not _SHA256_HEX_RE.match(digest):
            raise ValueError(f"artifact {rel!r} must carry a lowercase sha256 hex digest")
        resolved[rel] = digest

    base = Path(artifacts_dir) if artifacts_dir is not None else None
    for raw in artifact_paths or []:
        path = Path(raw)
        if base is not None and not path.is_absolute():
            path = base / path
        if not path.is_file():
            raise FileNotFoundError(f"artifact not found: {path}")
        rel = path.name if base is None else str(path.relative_to(base)).replace("\\", "/")
        resolved[rel] = sha256_file(path)

    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "project": PROJECT_NAME,
        "version": version,
        "git_sha": git_sha,
        "signing_key_id": key_id,
        "released_at_utc": (released_at_utc or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")),
        "artifacts": dict(sorted(resolved.items())),
    }
    return manifest


def sign_manifest(seed: bytes | str, manifest: Mapping[str, Any]) -> str:
    """Sign ``manifest`` and return the base64 signature (no padding trimmed)."""
    seed_bytes = bytes.fromhex(seed) if isinstance(seed, str) else seed
    return base64.b64encode(ed25519_sign(seed_bytes, canonical_json_bytes(manifest))).decode("ascii")


def decode_b64_exact(value: str, *, expected_len: int) -> bytes | None:
    try:
        raw = base64.b64decode(str(value).strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == expected_len else None


# ---------------------------------------------------------------------------
# Trusted key loading and verification
# ---------------------------------------------------------------------------


def default_release_keys_path() -> Path:
    return Path(__file__).with_name("release_keys.json")


def load_trusted_keys(path: str | Path | None = None) -> dict[str, bytes]:
    """Load ``{"keys": [{"key_id": ..., "public_key_b64": ...}]}``.

    Returns a mapping ``key_id -> 32-byte Ed25519 public key``.  A missing or
    empty key file yields an empty mapping (verification then refuses with
    ``no_trusted_keys`` instead of silently passing).
    """
    key_path = Path(path) if path is not None else default_release_keys_path()
    try:
        raw = json.loads(key_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取受信任发布密钥文件 {key_path}: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != TRUSTED_KEYS_SCHEMA_VERSION:
        raise ValueError(f"受信任发布密钥文件 schema 非法: {key_path}")
    keys: dict[str, bytes] = {}
    for item in raw.get("keys") or []:
        if not isinstance(item, dict):
            continue
        key_id = str(item.get("key_id") or "").strip()
        pub_b64 = str(item.get("public_key_b64") or "").strip()
        if not key_id:
            continue
        pub = decode_b64_exact(pub_b64, expected_len=32)
        if pub is None:
            raise ValueError(f"发布密钥 {key_id!r} 的公钥不是 32 字节 base64")
        keys[key_id] = pub
    return keys


def verify_release_manifest(
    *,
    manifest: Mapping[str, Any],
    signature_b64: str,
    trusted_keys: Mapping[str, bytes] | None = None,
    artifacts_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Verify a signed release manifest.

    Returns ``{"ok": bool, "reason": str, "checks": {...}, ...}``.  The manifest
    is rejected when any structural check, the signature, or (if
    ``artifacts_dir`` is given) the on-disk artifact hashes fail.
    """
    checks: dict[str, bool] = {}
    result: dict[str, Any] = {"ok": False, "checks": checks}

    def _fail(reason: str) -> dict[str, Any]:
        result["reason"] = reason
        return result

    if not isinstance(manifest, Mapping):
        return _fail("manifest_not_object")
    checks["schema_version"] = manifest.get("schema_version") == MANIFEST_SCHEMA_VERSION
    checks["project"] = manifest.get("project") == PROJECT_NAME
    version = str(manifest.get("version") or "").strip()
    checks["version"] = bool(version)
    git_sha = str(manifest.get("git_sha") or "").strip().lower()
    checks["git_sha"] = bool(_GIT_SHA_RE.match(git_sha))
    released = str(manifest.get("released_at_utc") or "").strip()
    try:
        datetime.fromisoformat(released.replace("Z", "+00:00"))
        checks["released_at_utc"] = bool(released)
    except ValueError:
        checks["released_at_utc"] = False
    artifacts = manifest.get("artifacts")
    checks["artifacts"] = isinstance(artifacts, Mapping)
    if not all(checks.values()):
        return _fail("manifest_schema_invalid")

    for rel, digest in artifacts.items():  # type: ignore[union-attr]
        rel_s = str(rel)
        if not rel_s or rel_s.startswith("/") or rel_s.startswith("\\") or ".." in Path(rel_s).parts:
            checks["artifact_paths"] = False
            return _fail("artifact_path_unsafe")
        if not _SHA256_HEX_RE.match(str(digest).strip().lower()):
            checks["artifact_paths"] = False
            return _fail("artifact_digest_invalid")
    checks["artifact_paths"] = True

    key_id = str(manifest.get("signing_key_id") or "").strip()
    checks["signing_key_id"] = bool(key_id)
    if not key_id:
        return _fail("manifest_schema_invalid")

    key_map = dict(trusted_keys or {})
    checks["trusted_key"] = key_id in key_map
    if key_id not in key_map:
        return _fail("no_pinned_key_for_key_id")
    signature = decode_b64_exact(signature_b64, expected_len=64)
    checks["signature_encoding"] = signature is not None
    if signature is None:
        return _fail("signature_malformed")
    payload = canonical_json_bytes(manifest)
    checks["signature"] = ed25519_verify(key_map[key_id], payload, signature)
    if not checks["signature"]:
        return _fail("signature_invalid")

    if artifacts_dir is not None:
        base = Path(artifacts_dir)
        ok = True
        for rel, digest in artifacts.items():  # type: ignore[union-attr]
            path = base / str(rel)
            try:
                actual = sha256_file(path)
            except OSError:
                ok = False
                checks[f"artifact:{rel}"] = False
                continue
            checks[f"artifact:{rel}"] = actual == str(digest).strip().lower()
            ok = ok and checks[f"artifact:{rel}"]
        if not ok:
            return _fail("artifact_hash_mismatch")

    result.update(
        {
            "ok": True,
            "reason": "verified",
            "version": version,
            "git_sha": git_sha,
            "key_id": key_id,
            "manifest_sha256": sha256_bytes(payload),
        }
    )
    return result


def verify_release_manifest_files(
    *,
    manifest_path: str | Path,
    signature_path: str | Path,
    keys_path: str | Path | None = None,
    artifacts_dir: str | Path | None = None,
) -> dict[str, Any]:
    """File-based wrapper used by the ``pquant verify-release`` CLI."""
    manifest_file = Path(manifest_path)
    signature_file = Path(signature_path)
    try:
        raw = manifest_file.read_bytes()
        if len(raw) > MAX_MANIFEST_BYTES:
            return {"ok": False, "reason": "manifest_too_large"}
        manifest = json.loads(raw.decode("utf-8"))
        sig_raw = signature_file.read_bytes()
        if len(sig_raw) > MAX_SIGNATURE_BYTES:
            return {"ok": False, "reason": "signature_file_too_large"}
        signature_b64 = sig_raw.decode("ascii").strip()
    except FileNotFoundError as exc:
        return {"ok": False, "reason": "file_not_found", "error": str(exc)}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"ok": False, "reason": "unreadable_input", "error": str(exc)}
    try:
        trusted = load_trusted_keys(keys_path)
    except ValueError as exc:
        return {"ok": False, "reason": "trusted_keys_invalid", "error": str(exc)}
    return verify_release_manifest(
        manifest=manifest,
        signature_b64=signature_b64,
        trusted_keys=trusted,
        artifacts_dir=artifacts_dir,
    )
