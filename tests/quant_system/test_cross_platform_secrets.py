"""跨平台凭据加密存储（Windows DPAPI + Linux/macOS/Docker NIST AES-256-GCM PQS2 信封）测试。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path

import pytest

from quant_system import secrets_store
from quant_system.secrets_store import (
    LEGACY_POSIX_PREFIX,
    POSIX_PREFIX,
    SecretStoreError,
    _LEGACY_PBKDF2_ITERATIONS,
    _PBKDF2_ITERATIONS,
    _derive_posix_keys,
    _posix_keystream,
    _posix_open,
    _posix_seal,
    app_data_dir,
    delete_secret,
    get_secret,
    get_secret_masked,
    has_secret,
    set_secret,
)


def _build_legacy_pqs1_blob(payload: bytes, key_material: bytes) -> bytes:
    salt = os.urandom(16)
    nonce = os.urandom(16)
    enc_key, mac_key = _derive_posix_keys(key_material, salt, _LEGACY_PBKDF2_ITERATIONS)
    stream = _posix_keystream(enc_key, nonce, len(payload))
    ciphertext = bytes(a ^ b for a, b in zip(payload, stream))
    authenticated = LEGACY_POSIX_PREFIX + salt + nonce + ciphertext
    tag = hmac.new(mac_key, authenticated, hashlib.sha256).digest()
    return authenticated + tag


def test_posix_seal_open_roundtrip_pqs2_aesgcm_and_600k_iterations():
    assert POSIX_PREFIX == b"PQS2"
    assert LEGACY_POSIX_PREFIX == b"PQS1"
    assert _PBKDF2_ITERATIONS == 600_000

    key = b"prismquant-test-master-key-material"
    for payload in (
        b"",
        b"sk-test-123456",
        b"A" * 256,
        '{"deepseek_api_key":"sk-secret-987654","note":"中文凭据"}'.encode("utf-8"),
    ):
        blob = _posix_seal(payload, key)
        assert blob.startswith(b"PQS2")
        encoded_iters = int.from_bytes(blob[4:8], "big")
        assert encoded_iters == 600_000
        # 4B magic + 4B iter + 16B salt + 12B GCM nonce + len(payload) + 16B GCM tag = 52 + len
        assert len(blob) == 52 + len(payload)
        if payload:
            assert payload not in blob
        assert _posix_open(blob, key) == payload


def test_legacy_pqs1_backward_compatible_read_and_auto_upgrade_on_write(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets_store, "_is_windows", lambda: False)
    master_key_str = "legacy-compatible-master-key-2025"
    monkeypatch.setenv("PRISMQUANT_MASTER_KEY", master_key_str)

    legacy_json = json.dumps(
        {"deepseek_api_key": "sk-legacy-pqs1-7788", "sec_user_agent": "PQ/1.0 a@b.com"}
    ).encode("utf-8")
    legacy_blob = _build_legacy_pqs1_blob(legacy_json, master_key_str.encode("utf-8"))
    assert legacy_blob.startswith(b"PQS1")
    assert _posix_open(legacy_blob, master_key_str.encode("utf-8")) == legacy_json

    store = tmp_path / "legacy-secrets.dpapi"
    store.write_bytes(legacy_blob)
    assert get_secret("deepseek_api_key", path=store) == "sk-legacy-pqs1-7788"

    # 新写入自动升级为 PQS2 (AES-256-GCM + 600k PBKDF2)
    set_secret("openai_api_key", "sk-upgraded-pqs2-9900", path=store)
    upgraded_bytes = store.read_bytes()
    assert upgraded_bytes.startswith(b"PQS2")
    assert int.from_bytes(upgraded_bytes[4:8], "big") == 600_000
    assert get_secret("deepseek_api_key", path=store) == "sk-legacy-pqs1-7788"
    assert get_secret("openai_api_key", path=store) == "sk-upgraded-pqs2-9900"


def test_posix_open_rejects_any_single_byte_tamper_and_wrong_key():
    key = b"prismquant-master-key"
    payload = b'{"schwab_app_key":"secret-app-key-9999","token":"abc"}'

    # 1) 默认 600k 迭代信封：关键区段（magic / iterations / salt / nonce / ct / tag）篡改检测
    default_blob = _posix_seal(payload, key)
    for idx in (0, 3, 4, 7, 8, 24, 35, 36, len(default_blob) - 1):
        tampered = bytearray(default_blob)
        tampered[idx] ^= 0x01
        with pytest.raises(SecretStoreError):
            _posix_open(bytes(tampered), key)

    # 2) 全字节逐位翻转覆盖测试（100k 迭代下覆盖每一个字节）
    blob = _posix_seal(payload, key, iterations=100_000)
    for idx in range(len(blob)):
        tampered = bytearray(blob)
        tampered[idx] ^= 0x01
        with pytest.raises(SecretStoreError):
            _posix_open(bytes(tampered), key)

    with pytest.raises(SecretStoreError):
        _posix_open(blob[:-1], key)

    with pytest.raises(SecretStoreError):
        _posix_open(blob, b"wrong-master-key")


def test_non_windows_secret_lifecycle_separated_master_key_and_legacy_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("PRISMQUANT_MASTER_KEY", raising=False)
    monkeypatch.delenv("PRISMQUANT_MASTER_KEY_FILE", raising=False)
    monkeypatch.setattr(secrets_store, "_is_windows", lambda: False)

    fake_home = tmp_path / "isolated_home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    cipher_dir = tmp_path / "ciphertext_dir"
    store = cipher_dir / "app-secrets.dpapi"
    secret_val = "sk-posix-commercial-998877"
    set_secret("deepseek_api_key", secret_val, path=store)

    raw_bytes = store.read_bytes()
    assert raw_bytes.startswith(b"PQS2")
    assert secret_val.encode("utf-8") not in raw_bytes

    # 新自动生成的主密钥必须与密文目录分离，位于 ~/.config/prismquant/master.key
    separated_key_file = fake_home / ".config" / "prismquant" / "master.key"
    assert separated_key_file.is_file()
    assert len(separated_key_file.read_text(encoding="utf-8").strip()) == 64
    assert not (cipher_dir / ".prismquant_master.key").exists()
    assert not (cipher_dir / "master.key").exists()

    assert has_secret("deepseek_api_key", path=store) is True
    assert get_secret("deepseek_api_key", path=store) == secret_val

    masked = get_secret_masked("deepseek_api_key", env_var="TEST_PQ_UNUSED", path=store)
    assert masked == {"configured": True, "masked": "****8877", "source": "dpapi"}
    assert secret_val not in json.dumps(masked)

    # 跨平台兼容：即使切回 nt，PQS2 信封文件仍可正常解密读取
    monkeypatch.setattr(secrets_store, "_is_windows", lambda: True)
    assert get_secret("deepseek_api_key", path=store) == secret_val

    monkeypatch.setattr(secrets_store, "_is_windows", lambda: False)
    assert delete_secret("deepseek_api_key", path=store) is True
    assert delete_secret("deepseek_api_key", path=store) is False
    assert get_secret("deepseek_api_key", path=store) == ""
    assert has_secret("deepseek_api_key", path=store) is False

    # PRISMQUANT_MASTER_KEY_FILE 显式路径支持
    explicit_kf = tmp_path / "custom_keystore" / "custom_master.key"
    monkeypatch.setenv("PRISMQUANT_MASTER_KEY_FILE", str(explicit_kf))
    store2 = tmp_path / "cipher2" / "app-secrets.dpapi"
    set_secret("deepseek_api_key", "sk-explicit-kf-1234", path=store2)
    assert explicit_kf.is_file()
    assert get_secret("deepseek_api_key", path=store2) == "sk-explicit-kf-1234"
    monkeypatch.delenv("PRISMQUANT_MASTER_KEY_FILE", raising=False)

    # 向后兼容：若密文同目录已存在历史 .prismquant_master.key，优先读取以解封历史密文
    legacy_dir = tmp_path / "legacy_colocated"
    legacy_dir.mkdir(parents=True)
    legacy_kf = legacy_dir / ".prismquant_master.key"
    legacy_km = "legacy-colocated-hex-key-material-0123456789abcdef"
    legacy_kf.write_text(legacy_km, encoding="utf-8")
    legacy_store = legacy_dir / "app-secrets.dpapi"
    legacy_store.write_bytes(
        _build_legacy_pqs1_blob(
            b'{"deepseek_api_key":"sk-colocated-legacy-4321"}',
            legacy_km.encode("utf-8"),
        )
    )
    assert get_secret("deepseek_api_key", path=legacy_store) == "sk-colocated-legacy-4321"


def test_non_windows_secret_with_env_master_key(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets_store, "_is_windows", lambda: False)
    monkeypatch.setenv("PRISMQUANT_MASTER_KEY", "docker-injected-master-key-v1")

    store = tmp_path / "docker-secrets.dpapi"
    set_secret("sec_user_agent", "PrismQuant/1.0 ops@example.com", path=store)
    assert not (tmp_path / ".prismquant_master.key").exists()
    assert get_secret("sec_user_agent", path=store) == "PrismQuant/1.0 ops@example.com"

    # 主密钥变更后无法解密，get_secret 安全回退为空（或 env_var）
    monkeypatch.setenv("PRISMQUANT_MASTER_KEY", "wrong-docker-master-key")
    assert get_secret("sec_user_agent", path=store) == ""


def test_app_data_dir_resolution(tmp_path, monkeypatch):
    custom_dir = tmp_path / "custom_secrets"
    monkeypatch.setenv("PRISMQUANT_SECRETS_DIR", str(custom_dir))
    assert app_data_dir() == custom_dir

    monkeypatch.delenv("PRISMQUANT_SECRETS_DIR", raising=False)
    monkeypatch.setattr(secrets_store, "_is_windows", lambda: True)
    local_app = tmp_path / "local_app"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    assert app_data_dir() == local_app / "PrismQuant"

    legacy_dir = local_app / "AIQuant"
    legacy_dir.mkdir(parents=True)
    assert app_data_dir() == legacy_dir

    monkeypatch.setattr(secrets_store, "_is_windows", lambda: False)
    fake_home = tmp_path / "posix_home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert secrets_store.app_data_dir() == fake_home / ".config" / "prismquant"
