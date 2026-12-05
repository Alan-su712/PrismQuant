# -*- coding: utf-8 -*-
"""Release manifest signing / verification tests.

Covers the pure-Python Ed25519 implementation (RFC 8032 test vector 1), the
canonical manifest contract, artifact hash checks, trusted-key loading and the
``pquant verify-release`` CLI plus the offline signer script.  The goal is that
``pquant verify-release`` can be trusted as a release gate: tampering with the
manifest, the signature, the key id or the artifacts must all be rejected.
"""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from quant_system.security.release_manifest import (
    MANIFEST_SCHEMA_VERSION,
    build_release_manifest,
    canonical_json_bytes,
    ed25519_public_key,
    ed25519_sign,
    ed25519_verify,
    generate_keypair,
    load_trusted_keys,
    sha256_bytes,
    sha256_file,
    sign_manifest,
    verify_release_manifest,
    verify_release_manifest_files,
)

ROOT = Path(__file__).resolve().parents[2]
KEY_ID = "prismquant-release-1"
# RFC 8032 section 7.1 test vector 1 (empty message).
RFC_SEED = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
RFC_PUB = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
RFC_SIG = bytes.fromhex(
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
)


def _trusted() -> dict[str, bytes]:
    return {KEY_ID: ed25519_public_key(RFC_SEED)}


def _manifest(*, version: str = "0.11.0", artifacts: dict[str, str] | None = None) -> dict:
    return build_release_manifest(
        version=version,
        git_sha="a" * 40,
        key_id=KEY_ID,
        artifacts=artifacts or {"dist/prismquant-0.11.0-py3-none-any.whl": "b" * 64},
        released_at_utc="2026-12-06T00:00:00Z",
    )


def _write_signed(tmp_path: Path, manifest: dict) -> tuple[Path, Path, Path]:
    manifest_path = tmp_path / "release_manifest.json"
    signature_path = tmp_path / "release_manifest.sig"
    keys_path = tmp_path / "release_keys.json"
    signature_b64 = sign_manifest(RFC_SEED, manifest)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    signature_path.write_text(signature_b64 + "\n", encoding="utf-8")
    keys_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "keys": [
                    {
                        "key_id": KEY_ID,
                        "public_key_b64": base64.b64encode(ed25519_public_key(RFC_SEED)).decode("ascii"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest_path, signature_path, keys_path


def test_ed25519_rfc8032_vector_one() -> None:
    assert ed25519_public_key(RFC_SEED) == RFC_PUB
    assert ed25519_sign(RFC_SEED, b"") == RFC_SIG
    assert ed25519_verify(RFC_PUB, b"", RFC_SIG) is True
    assert ed25519_verify(RFC_PUB, b"x", RFC_SIG) is False


def test_manifest_roundtrip_fields_and_digest() -> None:
    manifest = _manifest()
    signature = sign_manifest(RFC_SEED, manifest)
    res = verify_release_manifest(manifest=manifest, signature_b64=signature, trusted_keys=_trusted())
    assert res["ok"] is True, res
    assert res["reason"] == "verified"
    assert res["version"] == "0.11.0"
    assert res["git_sha"] == "a" * 40
    assert res["key_id"] == KEY_ID
    assert res["manifest_sha256"] == sha256_bytes(canonical_json_bytes(manifest))
    assert all(res["checks"].values()), res["checks"]


def test_manifest_schema_rejects_unsafe_artifact_path() -> None:
    manifest = _manifest()
    manifest["artifacts"] = {"../escape.whl": "c" * 64}
    res = verify_release_manifest(
        manifest=manifest, signature_b64=sign_manifest(RFC_SEED, manifest), trusted_keys=_trusted()
    )
    assert res["ok"] is False
    assert res["reason"] == "artifact_path_unsafe"


def test_manifest_tamper_and_wrong_key_rejected() -> None:
    manifest = _manifest()
    signature = sign_manifest(RFC_SEED, manifest)
    tampered = dict(manifest, version="9.99.9")
    res = verify_release_manifest(manifest=tampered, signature_b64=signature, trusted_keys=_trusted())
    assert res["ok"] is False and res["reason"] == "signature_invalid"

    other_seed = hashlib.sha256(b"other-release-key").digest()
    res = verify_release_manifest(
        manifest=manifest, signature_b64=signature, trusted_keys={KEY_ID: ed25519_public_key(other_seed)}
    )
    assert res["ok"] is False and res["reason"] == "signature_invalid"

    res = verify_release_manifest(
        manifest=manifest, signature_b64=signature, trusted_keys={"unknown-key": ed25519_public_key(other_seed)}
    )
    assert res["ok"] is False and res["reason"] == "no_pinned_key_for_key_id"


def test_verify_requires_trusted_keys_and_malformed_signature() -> None:
    manifest = _manifest()
    signature = sign_manifest(RFC_SEED, manifest)
    res = verify_release_manifest(manifest=manifest, signature_b64=signature, trusted_keys={})
    assert res["ok"] is False and res["reason"] == "no_pinned_key_for_key_id"
    res = verify_release_manifest(manifest=manifest, signature_b64="not-base64!!", trusted_keys=_trusted())
    assert res["ok"] is False and res["reason"] == "signature_malformed"


def test_artifact_hashes_checked_against_disk(tmp_path: Path) -> None:
    artifacts_dir = tmp_path / "dist"
    artifacts_dir.mkdir()
    wheel = artifacts_dir / "prismquant-0.11.0-py3-none-any.whl"
    wheel.write_bytes(b"fake-wheel-bytes")
    manifest = build_release_manifest(
        version="0.11.0",
        git_sha="c" * 40,
        key_id=KEY_ID,
        artifacts_dir=artifacts_dir,
        artifact_paths=[wheel.name],
        released_at_utc="2026-12-06T00:00:00Z",
    )
    assert manifest["artifacts"] == {"prismquant-0.11.0-py3-none-any.whl": sha256_file(wheel)}
    signature = sign_manifest(RFC_SEED, manifest)
    ok = verify_release_manifest(
        manifest=manifest, signature_b64=signature, trusted_keys=_trusted(), artifacts_dir=artifacts_dir
    )
    assert ok["ok"] is True, ok

    wheel.write_bytes(b"tampered-wheel")
    bad = verify_release_manifest(
        manifest=manifest, signature_b64=signature, trusted_keys=_trusted(), artifacts_dir=artifacts_dir
    )
    assert bad["ok"] is False and bad["reason"] == "artifact_hash_mismatch"


def test_load_trusted_keys_file_and_validation(tmp_path: Path) -> None:
    keys_path = tmp_path / "release_keys.json"
    keys_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "keys": [{"key_id": KEY_ID, "public_key_b64": base64.b64encode(RFC_PUB).decode("ascii")}],
            }
        ),
        encoding="utf-8",
    )
    keys = load_trusted_keys(keys_path)
    assert keys == {KEY_ID: RFC_PUB}
    assert load_trusted_keys(tmp_path / "missing.json") == {}

    bad_path = tmp_path / "bad_keys.json"
    bad_path.write_text(
        json.dumps({"schema_version": 1, "keys": [{"key_id": "k", "public_key_b64": "%%%"}]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_trusted_keys(bad_path)


def test_verify_files_wrapper_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = _manifest()
    manifest_path, signature_path, keys_path = _write_signed(tmp_path, manifest)

    res = verify_release_manifest_files(
        manifest_path=manifest_path, signature_path=signature_path, keys_path=keys_path
    )
    assert res["ok"] is True, res

    from quant_system.__main__ import main

    rc = main(
        [
            "verify-release",
            "--manifest",
            str(manifest_path),
            "--signature",
            str(signature_path),
            "--keys",
            str(keys_path),
            "--json",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert '"ok": true' in out and '"reason": "verified"' in out

    signature_path.write_text(base64.b64encode(b"\x00" * 64).decode("ascii"), encoding="utf-8")
    assert main(
        ["verify-release", "--manifest", str(manifest_path), "--signature", str(signature_path), "--keys", str(keys_path)]
    ) == 2


def test_offline_signer_script_end_to_end(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = dist / "prismquant-0.11.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel-for-signer-test")
    seed_file = tmp_path / "seed.hex"
    seed_file.write_text(RFC_SEED.hex(), encoding="utf-8")
    out_manifest = tmp_path / "release_manifest.json"
    out_sig = tmp_path / "release_manifest.sig"
    keys_path = tmp_path / "release_keys.json"
    keys_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "keys": [{"key_id": KEY_ID, "public_key_b64": base64.b64encode(RFC_PUB).decode("ascii")}],
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "sign_release_manifest.py"),
            "--version",
            "0.11.0",
            "--git-sha",
            "d" * 40,
            "--key-id",
            KEY_ID,
            "--private-key",
            str(seed_file),
            "--artifact",
            wheel.name,
            "--artifacts-dir",
            str(dist),
            "--out-manifest",
            str(out_manifest),
            "--out-signature",
            str(out_sig),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    res = verify_release_manifest_files(
        manifest_path=out_manifest,
        signature_path=out_sig,
        keys_path=keys_path,
        artifacts_dir=dist,
    )
    assert res["ok"] is True, res
    manifest = json.loads(out_manifest.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION
    assert manifest["artifacts"][wheel.name] == sha256_bytes(wheel.read_bytes())


def test_cross_check_with_cryptography() -> None:
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

    seed, pub_b64 = generate_keypair()
    seed_bytes = bytes.fromhex(seed)
    pub_bytes = base64.b64decode(pub_b64)
    message = b'release-manifest-cross-check'
    our_sig = ed25519_sign(seed_bytes, message)
    ref = Ed25519PrivateKey.from_private_bytes(seed_bytes)
    ref.public_key().verify(our_sig, message)  # raises on mismatch
    ref_sig = ref.sign(message)
    assert ed25519_verify(pub_bytes, message, ref_sig) is True
    assert Ed25519PublicKey.from_public_bytes(pub_bytes).verify(ref_sig, message) is None
