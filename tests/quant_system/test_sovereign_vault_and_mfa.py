"""PrismQuant 零信任三槽金库 (SovereignVault) 与离线 TOTP / QR 码红队测试。"""

from __future__ import annotations

import json
import socket
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from quant_system.security import (
    SovereignVault,
    VaultSealedError,
    VaultSecurityError,
    build_otpauth_uri,
    compute_totp,
    encode_qr_matrix,
    generate_recovery_key,
    generate_totp_secret,
    parse_pqkey_content,
    render_qr_svg,
    verify_totp,
)
from quant_system.security.totp_qr import (
    _GF_EXP,
    _GF_LOG,
    _QR_VERSION_SPECS,
    _compute_format_bits,
    _gf_mul,
    _mask_condition,
)


def _decode_qr_matrix_for_verification(grid: list[list[int]]) -> str:
    """独立校验 QR 矩阵的 Format BCH、Reed-Solomon 伴随式与 Byte Mode 解码还原。"""
    size = len(grid)
    version = (size - 17) // 4
    assert size == 17 + 4 * version and 1 <= version <= 6

    # 1. 读取左上 Format Info 并匹配合法掩码
    tl_coords = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    fmt_read = 0
    for r, c in tl_coords:
        fmt_read = (fmt_read << 1) | grid[r][c]

    matched_mask = None
    for m in range(8):
        if _compute_format_bits(m) == fmt_read:
            matched_mask = m
            break
    assert matched_mask is not None, f"无效的 Format Information: {bin(fmt_read)}"

    # 验证第二处分裂 Format Info 完全一致
    split_coords = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    fmt_split = 0
    for r, c in split_coords:
        fmt_split = (fmt_split << 1) | grid[r][c]
    assert fmt_split == fmt_read

    # 2. 重建功能模块掩膜以提取数据比特流
    is_func = [[False] * size for _ in range(size)]
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    is_func[r][c] = True

    _, data_per_block, ec_per_block, num_blocks, align_centers, _ = _QR_VERSION_SPECS[version]
    for cr in align_centers:
        for cc in align_centers:
            overlaps = (
                (cr <= 8 and cc <= 8)
                or (cr <= 8 and cc >= size - 9)
                or (cr >= size - 9 and cc <= 8)
            )
            if not overlaps:
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        is_func[cr + dr][cc + dc] = True

    for idx in range(8, size - 8):
        is_func[6][idx] = True
        is_func[idx][6] = True
    is_func[4 * version + 9][8] = True
    for r, c in tl_coords + split_coords:
        is_func[r][c] = True

    # 3. 反向 Zig-Zag 提取比特并去掩码
    bits: list[int] = []
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for c in (col, col - 1):
                if not is_func[r][c]:
                    bit = grid[r][c] ^ (1 if _mask_condition(matched_mask, r, c) else 0)
                    bits.append(bit)
        upward = not upward
        col -= 2

    total_cw = (data_per_block + ec_per_block) * num_blocks
    codewords = []
    for i in range(total_cw):
        val = 0
        for b in bits[i * 8 : (i + 1) * 8]:
            val = (val << 1) | b
        codewords.append(val)

    # 4. 解交织并验证 Reed-Solomon 伴随式全零
    total_data = data_per_block * num_blocks
    data_blocks = [[] for _ in range(num_blocks)]
    ec_blocks = [[] for _ in range(num_blocks)]
    for i in range(data_per_block):
        for b in range(num_blocks):
            data_blocks[b].append(codewords[i * num_blocks + b])
    for i in range(ec_per_block):
        for b in range(num_blocks):
            ec_blocks[b].append(codewords[total_data + i * num_blocks + b])

    for b in range(num_blocks):
        full_block = data_blocks[b] + ec_blocks[b]
        for j in range(ec_per_block):
            root = _GF_EXP[j]
            acc = 0
            for coef in full_block:
                acc = _gf_mul(acc, root) ^ coef
            assert acc == 0, f"RS 校验失败: block={b}, syndrome_{j}={acc}"

    # 5. 解码 Byte Mode 载荷
    data_bits: list[int] = []
    for cw in [x for blk in data_blocks for x in blk]:
        for shift in range(7, -1, -1):
            data_bits.append((cw >> shift) & 1)

    mode = 0
    for b in data_bits[:4]:
        mode = (mode << 1) | b
    assert mode == 0b0100

    byte_len = 0
    for b in data_bits[4:12]:
        byte_len = (byte_len << 1) | b

    out_bytes = bytearray()
    for i in range(byte_len):
        val = 0
        for b in data_bits[12 + i * 8 : 12 + (i + 1) * 8]:
            val = (val << 1) | b
        out_bytes.append(val)
    return out_bytes.decode("utf-8")


# ---------------------------------------------------------------------------
# 1. RFC 6238 TOTP 生成校验与防重放
# ---------------------------------------------------------------------------

def test_rfc6238_totp_vectors_and_replay_rejection() -> None:
    # RFC 6238 Appendix B SHA-1 标准向量 (ASCII "12345678901234567890")
    rfc_b32 = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert compute_totp(rfc_b32, timestamp=59, digits=8) == "94287082"
    assert compute_totp(rfc_b32, timestamp=59, digits=6) == "287082"
    assert compute_totp(rfc_b32, timestamp=1111111109, digits=6) == "081804"
    assert compute_totp(rfc_b32, timestamp=1111111111, digits=6) == "050471"
    assert compute_totp(rfc_b32, timestamp=1234567890, digits=6) == "005924"
    assert compute_totp(rfc_b32, timestamp=2000000000, digits=6) == "279037"

    secret = generate_totp_secret()
    assert len(secret) == 32
    assert "=" not in secret
    assert secret == secret.upper()

    base_ts = 1_700_000_010.0
    code_now = compute_totp(secret, timestamp=base_ts)
    assert len(code_now) == 6 and code_now.isdigit()

    # 兼容小写、空格与 '=' 填充
    padded_lower = f" {secret.lower()[:16]} {secret.lower()[16:]}===="
    assert compute_totp(padded_lower, timestamp=base_ts) == code_now

    replay_cache: set[tuple[int, str]] = set()
    ok1, step1 = verify_totp(
        secret,
        f" {code_now[:3]} {code_now[3:]} ",
        timestamp=base_ts,
        replay_cache=replay_cache,
    )
    assert ok1 is True and step1 == int(base_ts // 30)

    # 同一时间步内重放相同验证码，第二次必被拒绝
    ok2, step2 = verify_totp(
        secret,
        code_now,
        timestamp=base_ts + 5.0,
        replay_cache=replay_cache,
    )
    assert ok2 is False and step2 is None

    # 允许前后 1 个时间步窗口漂移
    prev_step_code = compute_totp(secret, timestamp=base_ts - 30.0)
    ok_prev, matched_prev = verify_totp(
        secret,
        prev_step_code,
        timestamp=base_ts,
        window=1,
        replay_cache=replay_cache,
    )
    assert ok_prev is True and matched_prev == int(base_ts // 30) - 1


# ---------------------------------------------------------------------------
# 2. 离线 QR Code SVG 编码器验证（零网络调用、Finder 角标、V1~V6 全版本解包）
# ---------------------------------------------------------------------------

def test_offline_qr_svg_rendering_and_matrix_decodability(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbid_network(*args, **kwargs):
        raise AssertionError("禁止在离线 QR 编码期间发起任何网络请求")

    monkeypatch.setattr(socket, "socket", _forbid_network)
    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    secret = generate_totp_secret()
    uri = build_otpauth_uri(secret, account="LiveVault", issuer="PrismQuant")
    assert uri.startswith("otpauth://totp/PrismQuant:LiveVault?secret=")
    assert f"&issuer=PrismQuant" in uri
    assert len(uri.encode("utf-8")) <= 106  # 落入 Version 5-L 容量内

    svg = render_qr_svg(uri, border=4, module_px=5)
    assert svg.startswith("<svg ")
    root = ET.fromstring(svg)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root.attrib["shape-rendering"] == "crispEdges"

    grid = encode_qr_matrix(uri)
    size = len(grid)
    assert size == 37  # Version 5 = 17 + 4*5 = 37
    expected_px = str((size + 8) * 5)
    assert root.attrib["width"] == expected_px
    assert root.attrib["height"] == expected_px
    assert root.attrib["viewBox"] == f"0 0 {size + 8} {size + 8}"

    # 检查三个 7x7 Finder 角标及 1px 白色分隔符
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(7):
            for dc in range(7):
                expected = 1 if (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)) else 0
                assert grid[top + dr][left + dc] == expected
    # Dark Module
    assert grid[4 * 5 + 9][8] == 1

    # 独立解码器反向校验 uri，确保 RS 与 Zig-Zag 100% 符合 ISO/IEC 18004
    assert _decode_qr_matrix_for_verification(grid) == uri

    # 测试 Version 1 ~ Version 6（含 V6 双块交织）全部可编码与无损还原
    for sample in (
        "PQ-V1-12345",                              # V1 (<=17B)
        "PQ-V2-" + ("A" * 20),                      # V2 (<=32B)
        "PQ-V3-" + ("B" * 40),                      # V3 (<=53B)
        "PQ-V4-" + ("C" * 65),                      # V4 (<=78B)
        uri,                                        # V5 (<=106B)
        "PQ-V6-" + ("Z" * 120),                     # V6 (<=134B, 2 blocks interleaved)
    ):
        mat = encode_qr_matrix(sample)
        assert _decode_qr_matrix_for_verification(mat) == sample


# ---------------------------------------------------------------------------
# Helper: 通用初始化四要素夹具
# ---------------------------------------------------------------------------

def _enroll_sample_vault(
    tmp_path: Path,
    *,
    now: float = 1_700_000_000.0,
    on_emergency_lock=None,
) -> tuple[SovereignVault, dict[str, object]]:
    vault_file = tmp_path / "vault.pqv"
    vault = SovereignVault(vault_file, on_emergency_lock=on_emergency_lock)

    totp_secret = generate_totp_secret()
    recovery_key = generate_recovery_key()
    master_password = "StrongLiveVault#2026"
    qa = [
        ("第一只交易标的代码？", "AAPL"),
        ("冷钱包存放城市？", "Zurich Lake"),
    ]
    initial_secrets = {
        "binance_api_key": "bn_live_key_alpha_9f2a",
        "binance_api_secret": "BINANCE_LIVE_SECRET_9988776655",
        "schwab_refresh_token": "SCHWAB_SUPER_SECRET_TOKEN_XYZ1",
    }

    init_code = compute_totp(totp_secret, timestamp=now)
    res = vault.enroll(
        master_password=master_password,
        security_qa=qa,
        totp_secret_b32=totp_secret,
        totp_code=init_code,
        recovery_key=recovery_key,
        initial_live_secrets=initial_secrets,
        ttl_seconds=3600,
        now=now,
    )
    assert res["ok"] is True
    return vault, {
        "vault_file": vault_file,
        "totp_secret": totp_secret,
        "recovery_key": recovery_key,
        "master_password": master_password,
        "qa": qa,
        "initial_secrets": initial_secrets,
        "now": now,
    }


# ---------------------------------------------------------------------------
# 3. 磁盘字节流密文隔离检查
# ---------------------------------------------------------------------------

def test_vault_disk_file_contains_no_plaintext_secrets(tmp_path: Path) -> None:
    vault, ctx = _enroll_sample_vault(tmp_path)
    vault_file: Path = ctx["vault_file"]  # type: ignore[assignment]
    raw_bytes = vault_file.read_bytes()

    forbidden_tokens = [
        str(ctx["master_password"]).encode("utf-8"),
        b"AAPL",
        b"aapl",
        b"Zurich Lake",
        b"zurich lake",
        str(ctx["recovery_key"]).encode("utf-8"),
        str(ctx["totp_secret"]).encode("utf-8"),
        b"BINANCE_LIVE_SECRET_9988776655",
        b"SCHWAB_SUPER_SECRET_TOKEN_XYZ1",
        b"bn_live_key_alpha_9f2a",
    ]
    for token in forbidden_tokens:
        assert token not in raw_bytes

    # recovery_key_hint 仅保留 SHA256 前 8 位，不泄露恢复密钥本身
    st = vault.status()
    assert len(st["recovery_key_hint"]) == 8
    assert st["recovery_key_hint"] not in str(ctx["recovery_key"])


# ---------------------------------------------------------------------------
# 4. 内存原地清零与封存态拒绝访问
# ---------------------------------------------------------------------------

def test_seal_and_zeroize_wipes_memory_and_blocks_secret_reads(tmp_path: Path) -> None:
    vault, _ = _enroll_sample_vault(tmp_path)
    dek_ref = vault._dek_buf
    assert dek_ref is not None and len(dek_ref) == 32 and any(b != 0 for b in dek_ref)

    vault.seal_and_zeroize()
    assert vault._dek_buf is None
    assert all(b == 0 for b in dek_ref)

    with pytest.raises(VaultSealedError):
        vault.get_live_secret("binance_api_secret")
    with pytest.raises(VaultSealedError):
        vault.set_live_secret("okx_api_key", "okx_secret_value")
    with pytest.raises(VaultSealedError):
        vault.delete_live_secret("binance_api_secret")
    with pytest.raises(VaultSealedError):
        vault.verify_step_up_mfa("123456")

    # 封存态仍可安全展示脱敏前缀索引
    masked = vault.list_masked_keys()
    assert masked["binance_api_key"] == "****9f2a"
    assert masked["binance_api_secret"] == "****6655"


# ---------------------------------------------------------------------------
# 5. 三条独立解封路径 + 实盘读写删 + TTL 自动过期清零
# ---------------------------------------------------------------------------

def test_three_unseal_paths_and_ttl_expiry(tmp_path: Path) -> None:
    vault, ctx = _enroll_sample_vault(tmp_path, now=1_700_000_000.0)
    totp_secret = str(ctx["totp_secret"])
    recovery_key = str(ctx["recovery_key"])
    master_password = str(ctx["master_password"])
    vault.seal_and_zeroize()

    # 路径 1：MFA + 主交易密码
    t1 = 1_700_000_060.0
    res1 = vault.unseal(
        totp_code=compute_totp(totp_secret, timestamp=t1),
        auth_method="password",
        master_password=master_password,
        ttl_seconds=120,
        now=t1,
    )
    assert res1["ok"] is True
    assert vault.get_live_secret("binance_api_secret", now=t1) == "BINANCE_LIVE_SECRET_9988776655"
    vault.set_live_secret("bybit_api_secret", "BYBIT_SECRET_7711", now=t1)
    assert vault.get_live_secret("bybit_api_secret", now=t1) == "BYBIT_SECRET_7711"

    # TTL 超时自动清零
    with pytest.raises(VaultSealedError):
        vault.get_live_secret("binance_api_secret", now=t1 + 121.0)
    assert vault._dek_buf is None

    # 路径 2：MFA + 安全问题答案（验证全半角/大小写/空格规范化）
    t2 = 1_700_000_240.0
    res2 = vault.unseal(
        totp_code=compute_totp(totp_secret, timestamp=t2),
        auth_method="questions",
        security_answers=["  ａａｐｌ ", "  zurich   LAKE "],
        ttl_seconds=120,
        now=t2,
    )
    assert res2["ok"] is True
    assert vault.get_live_secret("schwab_refresh_token", now=t2) == "SCHWAB_SUPER_SECRET_TOKEN_XYZ1"
    assert vault.delete_live_secret("bybit_api_secret", now=t2) is True
    assert vault.get_live_secret("bybit_api_secret", now=t2) == ""
    vault.seal_and_zeroize()

    # 路径 3：MFA + .pqkey 备份文件文本（含注释头尾与 JSON 两种格式）
    pqkey_text = (
        "# PrismQuant SovereignVault Offline Recovery Key\n"
        f"  {recovery_key.lower()}  \n"
        "# Keep offline in safe storage\n"
    )
    assert parse_pqkey_content(pqkey_text) == recovery_key
    json_pqkey = json.dumps({"account": "LiveVault", "recovery_key": recovery_key})
    assert parse_pqkey_content(json_pqkey) == recovery_key

    t3 = 1_700_000_360.0
    res3 = vault.unseal(
        totp_code=compute_totp(totp_secret, timestamp=t3),
        auth_method="recovery_key",
        recovery_key=pqkey_text,
        ttl_seconds=120,
        now=t3,
    )
    assert res3["ok"] is True
    assert vault.get_live_secret("binance_api_key", now=t3) == "bn_live_key_alpha_9f2a"


# ---------------------------------------------------------------------------
# 6. 缺 MFA / 错因子必失败 + 连续 5 次失败触发 emergency_locked 与急停回调
# ---------------------------------------------------------------------------

def test_missing_or_wrong_factors_and_five_failures_emergency_lockout(tmp_path: Path) -> None:
    emergency_events: list[dict] = []
    vault, ctx = _enroll_sample_vault(
        tmp_path,
        now=1_700_001_000.0,
        on_emergency_lock=emergency_events.append,
    )
    totp_secret = str(ctx["totp_secret"])
    master_password = str(ctx["master_password"])
    vault.seal_and_zeroize()

    # 第 1 次失败：缺少 MFA
    t = 1_700_001_030.0
    with pytest.raises(VaultSecurityError):
        vault.unseal(
            totp_code="",
            auth_method="password",
            master_password=master_password,
            now=t,
        )
    assert vault.status(now=t)["failed_attempts"] == 1

    # 第 2 次失败：错误密码（即使 MFA 正确，且消耗该步 MFA 防重放）
    t += 30.0
    valid_code_2 = compute_totp(totp_secret, timestamp=t)
    with pytest.raises(VaultSecurityError):
        vault.unseal(
            totp_code=valid_code_2,
            auth_method="password",
            master_password="WrongPassword999",
            now=t,
        )
    assert vault.status(now=t)["failed_attempts"] == 2

    # 同一步重放刚刚用过的 valid_code_2 即便密码正确也必失败（第 3 次失败 -> 锁定 15s）
    with pytest.raises(VaultSecurityError):
        vault.unseal(
            totp_code=valid_code_2,
            auth_method="password",
            master_password=master_password,
            now=t + 2.0,
        )
    st3 = vault.status(now=t + 2.0)
    assert st3["failed_attempts"] == 3
    assert st3["lockout_until"] == pytest.approx(t + 2.0 + 15.0)

    # 15s 冷却期内即便用新时间步正确双因子也被锁死拒绝
    with pytest.raises(VaultSecurityError, match="冷却锁定"):
        vault.unseal(
            totp_code=compute_totp(totp_secret, timestamp=t + 10.0),
            auth_method="password",
            master_password=master_password,
            now=t + 10.0,
        )

    # 冷却结束后第 4 次失败 -> 锁定 60s
    t4 = t + 35.0
    with pytest.raises(VaultSecurityError):
        vault.unseal(
            totp_code=compute_totp(totp_secret, timestamp=t4),
            auth_method="questions",
            security_answers=["wrong1", "wrong2"],
            now=t4,
        )
    assert vault.status(now=t4)["failed_attempts"] == 4
    assert vault.status(now=t4)["lockout_until"] == pytest.approx(t4 + 60.0)

    # 冷却结束后第 5 次失败 -> 立即 emergency_locked=True，锁定 900s 并触发急停回调
    t5 = t4 + 90.0
    with pytest.raises(VaultSecurityError):
        vault.unseal(
            totp_code="000000" if compute_totp(totp_secret, timestamp=t5) != "000000" else "999999",
            auth_method="password",
            master_password=master_password,
            now=t5,
        )
    st5 = vault.status(now=t5)
    assert st5["failed_attempts"] == 5
    assert st5["emergency_locked"] is True
    assert st5["lockout_until"] == pytest.approx(t5 + 900.0)
    assert len(emergency_events) == 1
    assert emergency_events[0]["reason"] == "brute_force_lockout"

    # 900s 后用正确 MFA + 恢复密钥可重新解封并清除 emergency_locked
    t_recover = t5 + 905.0
    res_rec = vault.unseal(
        totp_code=compute_totp(totp_secret, timestamp=t_recover),
        auth_method="recovery_key",
        recovery_key=str(ctx["recovery_key"]),
        now=t_recover,
    )
    assert res_rec["ok"] is True
    st_ok = vault.status(now=t_recover)
    assert st_ok["emergency_locked"] is False
    assert st_ok["failed_attempts"] == 0


# ---------------------------------------------------------------------------
# 7. Step-Up MFA 防重放 + 参数校验 + 密文篡改检测
# ---------------------------------------------------------------------------

def test_step_up_mfa_and_enroll_validation_and_tamper_detection(tmp_path: Path) -> None:
    # 弱口令 / 少于 2 题 / 错误 TOTP 初始化拦截
    bad_vault = SovereignVault(tmp_path / "bad.pqv")
    sec = generate_totp_secret()
    rk = generate_recovery_key()
    with pytest.raises(VaultSecurityError):
        bad_vault.enroll(
            master_password="short1",
            security_qa=[("Q1", "A1"), ("Q2", "A2")],
            totp_secret_b32=sec,
            totp_code=compute_totp(sec, timestamp=1000.0),
            recovery_key=rk,
            now=1000.0,
        )
    with pytest.raises(VaultSecurityError):
        bad_vault.enroll(
            master_password="OnlyLettersPassword",
            security_qa=[("Q1", "A1"), ("Q2", "A2")],
            totp_secret_b32=sec,
            totp_code=compute_totp(sec, timestamp=1000.0),
            recovery_key=rk,
            now=1000.0,
        )
    with pytest.raises(VaultSecurityError):
        bad_vault.enroll(
            master_password="ValidPass12345",
            security_qa=[("OnlyOneQ", "A1")],
            totp_secret_b32=sec,
            totp_code=compute_totp(sec, timestamp=1000.0),
            recovery_key=rk,
            now=1000.0,
        )
    assert not (tmp_path / "bad.pqv").exists()

    # Step-Up MFA 防重放
    vault, ctx = _enroll_sample_vault(tmp_path, now=1_700_002_000.0)
    t_step = 1_700_002_060.0
    step_code = compute_totp(str(ctx["totp_secret"]), timestamp=t_step)
    assert vault.verify_step_up_mfa(step_code, now=t_step) is True
    with pytest.raises(VaultSecurityError):
        vault.verify_step_up_mfa(step_code, now=t_step + 5.0)

    # 磁盘文件篡改检测
    vault_file: Path = ctx["vault_file"]  # type: ignore[assignment]
    corrupted = bytearray(vault_file.read_bytes())
    corrupted[-5] ^= 0xFF
    vault_file.write_bytes(bytes(corrupted))
    with pytest.raises(VaultSecurityError):
        vault.status()


# ---------------------------------------------------------------------------
# 8. factory_wipe_and_reset 彻底销毁重置
# ---------------------------------------------------------------------------

def test_factory_wipe_and_reset_phrase_guard_and_destruction(tmp_path: Path) -> None:
    vault, ctx = _enroll_sample_vault(tmp_path)
    t_now = float(ctx["now"])
    vault_file: Path = ctx["vault_file"]  # type: ignore[assignment]
    assert vault_file.exists()

    # 错误短语必被拒绝且保留原金库
    with pytest.raises(VaultSecurityError):
        vault.factory_wipe_and_reset(confirm_phrase="delete it")
    assert vault_file.exists()
    assert (
        vault.get_live_secret("binance_api_secret", now=t_now)
        == "BINANCE_LIVE_SECRET_9988776655"
    )

    # 正确短语彻底销毁金库、清零内存并恢复未注册初始态
    dek_ref = vault._dek_buf
    assert dek_ref is not None
    res = vault.factory_wipe_and_reset(confirm_phrase="销毁实盘金库并重置")
    assert res == {"ok": True, "wiped": True}
    assert all(b == 0 for b in dek_ref)
    assert vault.is_enrolled() is False
    assert not vault_file.exists()
    assert vault.status()["enrolled"] is False
    assert vault.list_masked_keys() == {}

    # 销毁后可重新初始化全新金库，并验证大小写 WIPE VAULT 短语同样生效
    new_sec = generate_totp_secret()
    new_rk = generate_recovery_key()
    t_new = 1_700_005_000.0
    re_res = vault.enroll(
        master_password="BrandNewVault999",
        security_qa=[("Q1?", "Ans1"), ("Q2?", "Ans2")],
        totp_secret_b32=new_sec,
        totp_code=compute_totp(new_sec, timestamp=t_new),
        recovery_key=new_rk,
        initial_live_secrets={"okx_secret": "OKX_NEW_1234"},
        now=t_new,
    )
    assert re_res["ok"] is True
    assert vault.get_live_secret("okx_secret", now=t_new) == "OKX_NEW_1234"
    assert vault.factory_wipe_and_reset(confirm_phrase="  wipe vault ") == {
        "ok": True,
        "wiped": True,
    }
    assert vault.is_enrolled() is False


# ---------------------------------------------------------------------------
# 9. PQV2 (AES-256-GCM) 与旧版 v1 向后兼容、会话持久化加固、非破坏性锁定与认证销毁
# ---------------------------------------------------------------------------

def test_pqv2_aesgcm_and_legacy_v1_vault_backward_compatibility(tmp_path: Path) -> None:
    import hashlib
    import hmac
    import os

    from quant_system.security import sovereign_vault as sv

    vault, ctx = _enroll_sample_vault(tmp_path, now=1_700_010_000.0)
    st = vault.status(now=1_700_010_000.0)
    assert st["version"] == 2
    assert st["vault_magic"] == "PQV2"

    payload_v2 = vault._read_vault_unlocked()
    assert payload_v2["version"] == 2
    assert payload_v2["vault_magic"] == "PQV2"
    assert payload_v2["live_secrets_cipher"]["v"] == "PQV2"
    assert payload_v2["live_secrets_cipher"]["alg"] == "AES-256-GCM"
    for slot_env in payload_v2["slots"].values():
        assert slot_env["v"] == "PQV2"
        assert slot_env["alg"] == "AES-256-GCM"

    # 构造旧版 v1 (BLAKE2b-512 CTR + HMAC-SHA256) 金库载荷并验证无缝只读解封
    def _legacy_v1_seal(pt: bytes, ek: bytes, mk: bytes, aad: bytes) -> dict[str, str]:
        nonce = os.urandom(16)
        stream = sv._blake2b_keystream(ek, nonce, len(pt))
        ct = bytes(a ^ b for a, b in zip(pt, stream))
        tag = hmac.new(mk, aad + nonce + ct, hashlib.sha256).digest()
        return {
            "nonce": sv._b64e(nonce),
            "ciphertext": sv._b64e(ct),
            "tag": sv._b64e(tag),
        }

    legacy_dek = os.urandom(32)
    pwd = "LegacyVaultPassword2024"
    salt = os.urandom(32)
    s_ek, s_mk = sv._derive_scrypt_keys(pwd.encode("utf-8"), salt)
    slot_pwd_v1 = _legacy_v1_seal(legacy_dek, s_ek, s_mk, b"slot_password")
    slot_pwd_v1["salt"] = sv._b64e(salt)

    d_ek, d_mk = sv._derive_dek_subkeys(legacy_dek)
    sec_raw = json.dumps({"binance_api_secret": "LEGACY_V1_BINANCE_SEC"}).encode("utf-8")
    totp_sec = generate_totp_secret()
    rk = generate_recovery_key()

    v1_vault = SovereignVault(tmp_path / "legacy_v1.pqv")
    v1_payload = {
        "version": 1,
        "enrolled_at": 1_700_010_000.0,
        "totp_secret_b32": totp_sec,
        "security_questions": ["Q1?", "Q2?"],
        "recovery_key_hint": "01234567",
        "slots": {"password": slot_pwd_v1, "questions": slot_pwd_v1, "recovery_key": slot_pwd_v1},
        "live_secrets_cipher": _legacy_v1_seal(sec_raw, d_ek, d_mk, b"live_secrets_v1"),
        "masked_index": {"binance_api_secret": "****_SEC"},
        "failed_attempts": 0,
        "lockout_until": 0.0,
        "emergency_locked": False,
        "emergency_reason": "",
    }
    v1_vault._write_vault_unlocked(v1_payload)

    t_u = 1_700_010_060.0
    v1_vault.unseal(
        totp_code=compute_totp(totp_sec, timestamp=t_u),
        auth_method="password",
        master_password=pwd,
        now=t_u,
    )
    assert v1_vault.get_live_secret("binance_api_secret", now=t_u) == "LEGACY_V1_BINANCE_SEC"

    # 更新密钥时自动升级密文为 PQV2 AES-256-GCM
    v1_vault.set_live_secret("okx_api_secret", "UPGRADED_TO_PQV2", now=t_u)
    upgraded_payload = v1_vault._read_vault_unlocked()
    assert upgraded_payload["version"] == 2
    assert upgraded_payload["live_secrets_cipher"]["v"] == "PQV2"
    assert v1_vault.get_live_secret("okx_api_secret", now=t_u) == "UPGRADED_TO_PQV2"


def test_session_hardening_no_disk_file_on_zero_ttl_and_24h_cap(tmp_path: Path) -> None:
    vault, ctx = _enroll_sample_vault(tmp_path, now=1_700_020_000.0)
    totp_sec = str(ctx["totp_secret"])
    pwd = str(ctx["master_password"])

    # 1) enroll 默认 ttl=3600 生成经双层加密的 .session 文件，跨实例可恢复且不含明文 DEK
    assert vault.session_path.is_file()
    raw_sess = vault.session_path.read_bytes()
    assert bytes(vault._dek_buf or b"") not in raw_sess

    restarted_vault = SovereignVault(vault.vault_path)
    assert (
        restarted_vault.get_live_secret("binance_api_secret", now=1_700_020_100.0)
        == "BINANCE_LIVE_SECRET_9988776655"
    )

    # 2) ttl_seconds <= 0 仅驻留内存，立即物理粉碎磁盘 .session 且不新写磁盘文件
    t_mem = 1_700_020_300.0
    res_mem = vault.unseal(
        totp_code=compute_totp(totp_sec, timestamp=t_mem),
        auth_method="password",
        master_password=pwd,
        ttl_seconds=0,
        now=t_mem,
    )
    assert res_mem["memory_only"] is True
    assert not vault.session_path.exists()
    assert vault.get_live_secret("binance_api_key", now=t_mem) == "bn_live_key_alpha_9f2a"

    # 新进程实例无法从磁盘恢复无限期会话
    cold_vault = SovereignVault(vault.vault_path)
    with pytest.raises(VaultSealedError):
        cold_vault.get_live_secret("binance_api_key", now=t_mem)

    # 3) 磁盘持久化 .session 票据的 TTL 硬上限为 86,400 秒 (24h)，超时立即拒绝恢复并粉碎票据
    t_cap = 1_700_020_600.0
    res_cap = vault.unseal(
        totp_code=compute_totp(totp_sec, timestamp=t_cap),
        auth_method="password",
        master_password=pwd,
        ttl_seconds=999_999,
        now=t_cap,
    )
    assert res_cap["disk_ttl_seconds"] == 86_400
    assert vault.session_path.is_file()
    within_24h_vault = SovereignVault(vault.vault_path)
    assert within_24h_vault.get_live_secret("binance_api_key", now=t_cap + 3600.0) == "bn_live_key_alpha_9f2a"

    expired_disk_vault = SovereignVault(vault.vault_path)
    with pytest.raises(VaultSealedError):
        expired_disk_vault.get_live_secret("binance_api_key", now=t_cap + 86_401.0)
    assert not vault.session_path.exists()


def test_six_plus_failures_trigger_3600s_nondestructive_lockout_without_shredding(
    tmp_path: Path,
) -> None:
    from quant_system.security.audit_chain import TamperEvidentAuditChain

    events: list[dict] = []
    chain = TamperEvidentAuditChain(tmp_path / "vault_audit.jsonl")
    vault_file = tmp_path / "vault_nodestruct.pqv"
    vault = SovereignVault(vault_file, on_emergency_lock=events.append, audit_chain=chain)

    totp_sec = generate_totp_secret()
    rk = generate_recovery_key()
    pwd = "ResilientVault#2026"
    t0 = 1_700_030_000.0
    vault.enroll(
        master_password=pwd,
        security_qa=[("Q1?", "A1"), ("Q2?", "A2")],
        totp_secret_b32=totp_sec,
        totp_code=compute_totp(totp_sec, timestamp=t0),
        recovery_key=rk,
        initial_live_secrets={"binance_api_secret": "CRITICAL_USER_API_SECRET_DO_NOT_SHRED"},
        now=t0,
    )
    vault.seal_and_zeroize()

    # 连续触发 5 次失败进入 900s emergency_locked
    cur = t0 + 60.0
    for step_wait in (0.0, 1.0, 2.0, 20.0, 70.0):
        cur += step_wait
        with pytest.raises(VaultSecurityError):
            vault.unseal(totp_code="000000", auth_method="password", master_password="bad", now=cur)
    assert vault.status(now=cur)["failed_attempts"] == 5
    assert vault.status(now=cur)["emergency_locked"] is True

    # 900s 冷却结束后第 6 次失败：触发 3600s VAULT_BRUTE_FORCE_LOCKED，绝不删库！
    t6 = cur + 905.0
    with pytest.raises(VaultSecurityError, match="VAULT_BRUTE_FORCE_LOCKED"):
        vault.unseal(
            totp_code=compute_totp(totp_sec, timestamp=t6),
            auth_method="password",
            master_password="WrongPasswordOnAttempt6",
            now=t6,
        )
    assert vault_file.is_file()
    st6 = vault.status(now=t6)
    assert st6["failed_attempts"] == 6
    assert st6["emergency_locked"] is True
    assert st6["emergency_reason"] == "VAULT_BRUTE_FORCE_LOCKED"
    assert st6["lockout_until"] == pytest.approx(t6 + 3600.0)
    assert any(e.get("event") == "VAULT_BRUTE_FORCE_LOCKED" for e in events)
    assert any(r["event"] == "VAULT_BRUTE_FORCE_LOCKED" for r in chain.recent_entries())

    # 3600s 冷却后已处于 VAULT_BRUTE_FORCE_LOCKED：即使用正确交易密码也被拒（强制要求 recovery_key），且金库始终完好
    t7 = t6 + 3605.0
    with pytest.raises(VaultSecurityError, match="VAULT_BRUTE_FORCE_LOCKED"):
        vault.unseal(
            totp_code=compute_totp(totp_sec, timestamp=t7),
            auth_method="password",
            master_password=pwd,
            now=t7,
        )
    assert vault_file.is_file()

    # 再次等 3600s 冷却结束后，凭真实 recovery_key + 新鲜 TOTP 完美解封并找回原密钥
    t_unlock = t7 + 3605.0
    res_ok = vault.unseal(
        totp_code=compute_totp(totp_sec, timestamp=t_unlock),
        auth_method="recovery_key",
        recovery_key=rk,
        now=t_unlock,
    )
    assert res_ok["ok"] is True
    assert (
        vault.get_live_secret("binance_api_secret", now=t_unlock)
        == "CRITICAL_USER_API_SECRET_DO_NOT_SHRED"
    )


def test_authenticated_factory_wipe_verification_and_guards(tmp_path: Path) -> None:
    vault, ctx = _enroll_sample_vault(tmp_path, now=1_700_040_000.0)
    totp_sec = str(ctx["totp_secret"])
    rk = str(ctx["recovery_key"])
    pwd = str(ctx["master_password"])
    vault_file: Path = ctx["vault_file"]  # type: ignore[assignment]

    # require_auth=True 时无凭据或错凭据必抛 VAULT_WIPE_AUTH_REQUIRED 且不删库
    with pytest.raises(VaultSecurityError, match="VAULT_WIPE_AUTH_REQUIRED"):
        vault.factory_wipe_and_reset(confirm_phrase="WIPE VAULT", require_auth=True)
    assert vault_file.is_file()

    t1 = 1_700_040_060.0
    with pytest.raises(VaultSecurityError, match="VAULT_WIPE_AUTH_REQUIRED"):
        vault.factory_wipe_and_reset(
            confirm_phrase="WIPE VAULT",
            require_auth=True,
            master_password="WrongPassword123",
            totp_code=compute_totp(totp_sec, timestamp=t1),
            now=t1,
        )
    assert vault_file.is_file()

    # 常规状态下：正确 master_password + 新鲜 TOTP 验证通过并成功销毁
    t2 = 1_700_040_120.0
    valid_totp = compute_totp(totp_sec, timestamp=t2)
    assert vault.verify_wipe_credentials(master_password=pwd, totp_code=valid_totp, now=t2) is True
    res_wipe1 = vault.factory_wipe_and_reset(
        confirm_phrase="WIPE VAULT",
        require_auth=True,
        master_password=pwd,
        totp_code=valid_totp,
        now=t2,
    )
    assert res_wipe1 == {"ok": True, "wiped": True}
    assert not vault_file.is_file()

    # 重新注册并进入 emergency_locked：此时 master_password+TOTP 不允许销毁，唯有真实 recovery_key 可销毁
    vault2, ctx2 = _enroll_sample_vault(tmp_path / "sub", now=1_700_041_000.0)
    vault2.seal_and_zeroize(emergency=True, reason="manual_lock")
    t3 = 1_700_041_060.0
    with pytest.raises(VaultSecurityError, match="VAULT_WIPE_AUTH_REQUIRED"):
        vault2.factory_wipe_and_reset(
            confirm_phrase="WIPE VAULT",
            require_auth=True,
            master_password=str(ctx2["master_password"]),
            totp_code=compute_totp(str(ctx2["totp_secret"]), timestamp=t3),
            now=t3,
        )
    assert vault2.is_enrolled() is True

    res_wipe2 = vault2.factory_wipe_and_reset(
        confirm_phrase="WIPE VAULT",
        require_auth=True,
        recovery_key=str(ctx2["recovery_key"]),
        now=t3,
    )
    assert res_wipe2 == {"ok": True, "wiped": True}
    assert vault2.is_enrolled() is False
