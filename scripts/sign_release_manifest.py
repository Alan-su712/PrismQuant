#!/usr/bin/env python3
"""Offline signer for PrismQuant release manifests.

This script is a **maintainer-only** step.  It is run on a machine that holds
the Ed25519 release signing seed (never commit the seed, never store it in
`.runtime`).  The produced manifest + signature are published next to the
wheel, so users can run:

    pquant verify-release --manifest release_manifest.json \\
        --signature release_manifest.sig --artifacts-dir .

Usage
-----
    python scripts/sign_release_manifest.py \\
        --version 0.11.0 \\
        --git-sha <40-char-commit> \\
        --key-id prismquant-release-1 \\
        --private-key ~/pq-release-seed.hex \\
        --artifact dist/prismquant-0.11.0-py3-none-any.whl \\
        --out-manifest dist/release_manifest.json \\
        --out-signature dist/release_manifest.sig

`--artifact` may be repeated (wheel, sdist, checksums, ...).  When artifacts
are passed with `--artifacts-dir`, hashes are computed for the files and their
paths are stored relative to that directory.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quant_system.security.release_manifest import (  # noqa: E402
    build_release_manifest,
    ed25519_public_key,
    sign_manifest,
)


def _load_seed(raw: str) -> bytes:
    text = raw.strip()
    try:
        seed = bytes.fromhex(text)
        if len(seed) == 32:
            return seed
    except ValueError:
        pass
    try:
        seed = base64.b64decode(text, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"发布私钥必须是 32 字节 seed（hex 或 base64）: {exc}") from exc
    if len(seed) != 32:
        raise SystemExit("发布私钥必须是 32 字节 seed（hex 或 base64）")
    return seed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign a PrismQuant release manifest (offline, maintainer-only)")
    parser.add_argument("--version", required=True, help="发布版本号，如 0.11.0")
    parser.add_argument("--git-sha", required=True, help="被签名 commit 的 40 位 sha")
    parser.add_argument("--key-id", required=True, help="密钥标识，如 prismquant-release-1")
    parser.add_argument("--private-key", required=True, help="32 字节 Ed25519 seed 文件（hex 或 base64）")
    parser.add_argument("--artifact", action="append", default=[], help="产物文件路径，可重复")
    parser.add_argument("--artifacts-dir", default="", help="产物根目录；产物路径将以相对路径写入清单")
    parser.add_argument("--released-at", default="", help="ISO-8601 UTC 时间；默认当前时间")
    parser.add_argument("--out-manifest", required=True, help="输出的 release_manifest.json")
    parser.add_argument("--out-signature", required=True, help="输出的 release_manifest.sig（base64）")
    args = parser.parse_args(argv)

    seed_path = Path(args.private_key).expanduser()
    try:
        seed = _load_seed(seed_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"无法读取发布私钥文件: {exc}") from exc
    pub = base64.b64encode(ed25519_public_key(seed)).decode("ascii")

    artifacts_dir = Path(args.artifacts_dir) if args.artifacts_dir else None
    try:
        manifest = build_release_manifest(
            version=args.version,
            git_sha=args.git_sha,
            key_id=args.key_id,
            artifacts_dir=artifacts_dir,
            artifact_paths=list(args.artifact) or None,
            released_at_utc=args.released_at or None,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise SystemExit(f"构建发布清单失败: {exc}") from exc
    if not manifest["artifacts"]:
        raise SystemExit("拒绝签名：清单没有任何产物（至少传一个 --artifact）")

    signature = sign_manifest(seed, manifest)

    out_manifest = Path(args.out_manifest)
    out_signature = Path(args.out_signature)
    out_manifest.parent.mkdir(parents=True, exist_ok=True)
    out_signature.parent.mkdir(parents=True, exist_ok=True)
    out_manifest.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    out_signature.write_text(signature + "\n", encoding="utf-8", newline="\n")

    print(
        json.dumps(
            {
                "ok": True,
                "key_id": args.key_id,
                "public_key_b64": pub,
                "version": manifest["version"],
                "git_sha": manifest["git_sha"],
                "artifacts": len(manifest["artifacts"]),
                "manifest": str(out_manifest),
                "signature": str(out_signature),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
