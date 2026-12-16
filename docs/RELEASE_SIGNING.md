# Release Signing & Verification / 发布签名与校验

PrismQuant 的在线更新只从**显式配置的 `owner/repo`** 通过 https 拉取，从不信任本机
`git origin`。这挡住了本地重定向，但挡不住上游仓库被投毒、镜像/域名劫持或
typosquatting。发布清单（release manifest）用 Ed25519 签名补上这一环：

- 清单是**规范化 JSON**（键排序、无空白），签名覆盖精确字节；
- 清单包含版本号、被签 commit 的 `git_sha`、以及每个发布产物的 SHA-256；
- 签名用 Ed25519，公钥固定内置在 `quant_system/security/release_keys.json`（也可用
  `--keys` 指定，用于轮换）；
- 校验器是**纯 Python（RFC 8032）**，用户侧零额外依赖；签名是维护者离线步骤。

> 该能力覆盖：产物替换、镜像/镜像站投毒、域名劫持、仓库内恶意 commit 被发布成"新版本"。
> 它不覆盖：签名私钥本身被盗、供应链上游（GitHub/构建机）整体失陷、源码逻辑后门。
> 后两者靠 PR review、CI 与最小权限运维，不靠签名。

## 1. 一次性生成发布密钥（离线）

```bash
python -c "from quant_system.security.release_manifest import generate_keypair; print(generate_keypair())"
# 输出: ('<64 位 hex seed>', '<32 字节公钥 base64>')
```

- `seed`：只存在离线签名机（或硬件钱包式介质），**绝不**进 git、`.runtime`、环境变量或 CI secrets 之外的任何地方；
- `public_key_b64`：写入 `quant_system/security/release_keys.json`：

```json
{
  "schema_version": 1,
  "keys": [
    {"key_id": "pq-release-2026-6c048009b556", "public_key_b64": "<32 字节 base64>"}
  ]
}
```

当前仓库的 `quant_system/security/release_keys.json` 已内置固定公钥 `pq-release-2026-6c048009b556`。
若传入未登记的 `key_id` 或配置中 `keys` 为空，`verify-release` 会以 `no_pinned_key_for_key_id`
拒绝——"没有信任锚"永远不等于"校验通过"。

## 2. 发布时签名（维护者）

```bash
python -m build --wheel
python scripts/sign_release_manifest.py \
  --version 0.33.0 \
  --git-sha "$(git rev-parse HEAD)" \
  --key-id pq-release-2026-6c048009b556 \
  --private-key ~/offline/pq-release-seed.hex \
  --artifact prismquant_os-0.33.0-py3-none-any.whl \
  --artifacts-dir dist \
  --out-manifest dist/release_manifest.json \
  --out-signature dist/release_manifest.sig
```

把 `release_manifest.json` 与 `release_manifest.sig` 与 wheel 一起上传到 Release
assets。签名脚本会打印公钥，发布者应核对它与 `release_keys.json` 中 `key_id`
对应值一致后再发布。

## 3. 用户校验

```bash
# 只验签清单（不需要下载产物）
pquant verify-release --manifest release_manifest.json --signature release_manifest.sig

# 同时校验本地产物哈希（推荐）
pquant verify-release --manifest release_manifest.json --signature release_manifest.sig \
  --artifacts-dir dist --json
```

成功输出 `✅ 发布清单签名有效 · version=… · git_sha=… · key_id=…`，退出码 0；
失败退出码 2，并给出原因（`signature_invalid` / `no_pinned_key_for_key_id` /
`artifact_hash_mismatch` / `manifest_schema_invalid` 等）。

## 4. CI 中的强制门（推荐）

在发布 workflow 里，上传/打 tag 之前加一步：

```bash
python scripts/sign_release_manifest.py ... # 或从受保护的 secret 解密后的离线签名
python -m pytest tests/quant_system/test_release_manifest.py -q
pquant verify-release --manifest dist/release_manifest.json \
  --signature dist/release_manifest.sig --artifacts-dir dist
```

`apply_github_update` 目前只做"仓库钉死 + ff-only"，**签名校验在发布侧/CI 侧强制执行**；
把 `verify-release` 接进应用内自动更新流是后续工作（需要先确定清单下载来源与拒更
策略），在此之前请把自动更新视为"便捷路径"、把 Release 页的签名校验视为"信任路径"。

## 5. 轮换与吊销

1. 生成新密钥对，在 `release_keys.json` 追加新的 `key_id`（旧 key 保留，历史 Release 仍可验）；
2. 新版本用新 `key_id` 签名，并用新旧两把钥匙各验证一次；
3. 私钥泄露时：立即从 `release_keys.json` 删除对应 `key_id` 并发布安全公告；已发布的
   旧版本只能靠用户手动校验清单的 `released_at_utc`/`git_sha` 做时间线判断，签名本身
   无法区分"泄露前/后"。

## 6. 测试

`tests/quant_system/test_release_manifest.py` 覆盖：RFC 8032 官方向量、规范化字节、
篡改清单/签名/密钥、产物哈希不符、不安全产物路径、空信任锚、离线签名脚本端到端，
以及与 `cryptography` 库的交叉验证（有该库时自动启用，否则 skip）。
