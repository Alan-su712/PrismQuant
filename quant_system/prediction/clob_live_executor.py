"""预测市场 Phase 4：Polymarket CLOB EIP-712 Maker Post-Only 实盘执行适配器与 5 重不可绕过准入门禁。

安全与合规红线：
1. 私钥 `polymarket_private_key` 强制归属 `LIVE_TRADING_SECRET_KEYS`，仅允许托管于 PrismVault 三槽加密金库；
2. 任何非 DRY_RUN 实盘请求必须同时通过 5 重硬性闸门：
   - 模拟盘独立到期校准样本 >= 100 笔；
   - 样本外模型 Brier Score 严格优于市场基线且累计模拟已实现盈利 > 0；
   - PrismVault MFA 金库已初始化、处于解封态且已配置 Polygon 私钥；
   - 全局 KILL_SWITCH 未激活且未触发单日亏损熔断；
   - 单笔金额严格 <= $50 且强制 Maker Post-Only 限价单（永不市价盲扫吃滑点）。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.engine.runner import is_kill_switch_active
from quant_system.prediction.auto_runner import load_prediction_auto_status
from quant_system.prediction.polymarket_client import PREDICTION_LIVE_SINGLE_ORDER_CAP_USD
from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config
from quant_system.secrets_store import get_secret, get_vault_for_secrets_path

POLYGON_CHAIN_ID = 137
POLYMARKET_CTF_EXCHANGE = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"
POLYMARKET_NEG_RISK_EXCHANGE = "0xC5d563A36AE78145C45a50134d48A1215220f80a"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
LIVE_REQUIRED_BRIER_SAMPLES = 100
USDC_DECIMALS = 1_000_000


def compute_maker_post_only_price(
    *,
    best_bid: float,
    best_ask: float,
    side: str = "BUY",
    tick: float = 0.01,
) -> dict[str, Any]:
    """计算严格不成交于对手盘的 Maker Post-Only 挂单价格与预计节省滑点（bps）。"""
    bid = max(0.01, min(0.98, float(best_bid or 0.49)))
    ask = max(0.02, min(0.99, float(best_ask or 0.51)))
    if ask <= bid:
        ask = min(0.99, round(bid + tick, 4))
    spread = max(tick, round(ask - bid, 4))
    s = str(side or "BUY").strip().upper()

    if s == "BUY":
        # 若买卖价差 >= 2 tick，向前加 1 tick 排在买一最前但仍严格低于卖一确保 Post-Only 不吃单
        limit_px = round(bid + tick, 4) if spread >= (2.0 * tick - 1e-9) else round(bid, 4)
        limit_px = max(0.01, min(round(ask - tick, 4), limit_px))
        saved_bps = round(((ask - limit_px) / max(0.01, ask)) * 10_000.0, 1)
    else:
        limit_px = round(ask - tick, 4) if spread >= (2.0 * tick - 1e-9) else round(ask, 4)
        limit_px = min(0.99, max(round(bid + tick, 4), limit_px))
        saved_bps = round(((limit_px - bid) / max(0.01, bid)) * 10_000.0, 1)

    return {
        "side": s,
        "post_only": True,
        "best_bid": round(bid, 4),
        "best_ask": round(ask, 4),
        "maker_limit_price": round(limit_px, 4),
        "spread_cents": round(spread * 100.0, 2),
        "estimated_slippage_saved_bps": max(0.0, saved_bps),
    }


def build_clob_eip712_order_typed_data(
    *,
    token_id: str,
    side: str = "BUY",
    limit_price: float = 0.50,
    stake_usd: float = 10.0,
    maker_address: str = ZERO_ADDRESS,
    neg_risk: bool = False,
    fee_rate_bps: int = 0,
    expiration_seconds: int = 240,
    nonce: int = 0,
    salt: int | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """按 Polymarket Polygon CTF Exchange 官方 EIP-712 规范构造结构化限价单载荷（零私钥外泄）。"""
    px = max(0.01, min(0.99, float(limit_price)))
    stake = max(1.0, min(PREDICTION_LIVE_SINGLE_ORDER_CAP_USD, float(stake_usd)))
    shares = stake / px
    s = str(side or "BUY").strip().upper()
    side_int = 0 if s == "BUY" else 1

    # CTF Exchange USDC 6 位精度：BUY 时 makerAmount=USDC, takerAmount=CTF shares；SELL 反之
    usdc_atomic = int(round(stake * USDC_DECIMALS))
    shares_atomic = int(round(shares * USDC_DECIMALS))
    maker_amt = usdc_atomic if side_int == 0 else shares_atomic
    taker_amt = shares_atomic if side_int == 0 else usdc_atomic

    cur_ts = int(now_ts if now_ts is not None else time.time())
    exp_ts = cur_ts + max(30, min(86_400, int(expiration_seconds)))
    order_salt = int(salt if salt is not None else secrets.randbits(48))
    verifying_contract = POLYMARKET_NEG_RISK_EXCHANGE if neg_risk else POLYMARKET_CTF_EXCHANGE
    clean_addr = str(maker_address or ZERO_ADDRESS).strip()
    if not clean_addr.startswith("0x") or len(clean_addr) != 42:
        clean_addr = ZERO_ADDRESS

    typed_data = {
        "domain": {
            "name": "Polymarket CTF Exchange",
            "version": "1",
            "chainId": POLYGON_CHAIN_ID,
            "verifyingContract": verifying_contract,
        },
        "primaryType": "Order",
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "Order": [
                {"name": "salt", "type": "uint256"},
                {"name": "maker", "type": "address"},
                {"name": "signer", "type": "address"},
                {"name": "taker", "type": "address"},
                {"name": "tokenId", "type": "uint256"},
                {"name": "makerAmount", "type": "uint256"},
                {"name": "takerAmount", "type": "uint256"},
                {"name": "expiration", "type": "uint256"},
                {"name": "nonce", "type": "uint256"},
                {"name": "feeRateBps", "type": "uint256"},
                {"name": "side", "type": "uint8"},
                {"name": "signatureType", "type": "uint8"},
            ],
        },
        "message": {
            "salt": str(order_salt),
            "maker": clean_addr,
            "signer": clean_addr,
            "taker": ZERO_ADDRESS,
            "tokenId": str(token_id or "0"),
            "makerAmount": str(maker_amt),
            "takerAmount": str(taker_amt),
            "expiration": str(exp_ts),
            "nonce": str(max(0, int(nonce))),
            "feeRateBps": str(max(0, int(fee_rate_bps))),
            "side": side_int,
            "signatureType": 0,
        },
    }
    canonical = json.dumps(typed_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = "0x" + hashlib.sha256(canonical).hexdigest()
    return {
        "typed_data": typed_data,
        "payload_sha256": digest,
        "summary": {
            "side": s,
            "post_only": True,
            "limit_price": round(px, 4),
            "stake_usd": round(stake, 2),
            "shares": round(shares, 4),
            "chain_id": POLYGON_CHAIN_ID,
            "verifying_contract": verifying_contract,
            "expiration_utc": datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat(timespec="seconds"),
        },
    }


def evaluate_prediction_live_gate(
    *,
    ledger_state: dict[str, Any] | None = None,
    auto_status: dict[str, Any] | None = None,
    cfg: UserRuntimeConfig | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    ledger_path: Path | None = None,
    status_path: Path | None = None,
    stake_usd: float = 10.0,
    post_only: bool = True,
) -> dict[str, Any]:
    """逐项核验预测市场实盘 5 重不可绕过安全闸门。"""
    rt_cfg = cfg or load_runtime_config(runtime_config_path)
    lg = ledger_state if ledger_state is not None else load_prediction_paper_ledger(
        path=ledger_path,
        initial_capital=rt_cfg.prediction_paper_capital_usd,
    )
    auto = auto_status if auto_status is not None else load_prediction_auto_status(path=status_path, cfg=rt_cfg)

    settled = list(lg.get("settled") or [])
    brier_rows = [s for s in settled if s.get("model_brier") is not None and s.get("market_brier") is not None]
    n_brier = len(brier_rows)
    brier_m = lg.get("brier_score")
    brier_mkt = lg.get("market_baseline_brier")
    realized = float(lg.get("realized_pnl_usd") or 0.0)

    c1_pass = n_brier >= LIVE_REQUIRED_BRIER_SAMPLES
    c2_pass = bool(
        isinstance(brier_m, (int, float))
        and isinstance(brier_mkt, (int, float))
        and float(brier_m) < float(brier_mkt)
        and realized > 0.0
    )

    # 金库与 Polygon 私钥零信任核查（不泄露任何私钥明文）
    vault = get_vault_for_secrets_path(secrets_path)
    v_enrolled = vault.is_enrolled()
    v_status = vault.status() if v_enrolled else {"sealed": True, "masked_keys": {}}
    v_unsealed = bool(v_enrolled and not v_status.get("sealed", True))
    has_pk = bool(get_secret("polymarket_private_key", env_var="POLYMARKET_PRIVATE_KEY", path=secrets_path))
    c3_pass = bool(v_enrolled and v_unsealed and has_pk)

    kill_active = bool(is_kill_switch_active())
    vault_emergency = bool(v_status.get("emergency_locked"))
    daily_halted = bool(auto.get("daily_loss_halted"))
    c4_pass = (not kill_active) and (not vault_emergency) and (not daily_halted)

    stk = float(stake_usd)
    c5_pass = bool(0.5 <= stk <= PREDICTION_LIVE_SINGLE_ORDER_CAP_USD and bool(post_only))

    checks = [
        {
            "id": "brier_samples",
            "title": "样本外到期校准满 100 笔",
            "passed": c1_pass,
            "current": f"{n_brier} / {LIVE_REQUIRED_BRIER_SAMPLES} 笔",
            "required": f">= {LIVE_REQUIRED_BRIER_SAMPLES} 笔标准到期结算",
            "detail": "强制先通过足够多的独立到期结算检验统计显著性，拒绝小样本盲目上实盘",
        },
        {
            "id": "brier_outperform",
            "title": "模型 Brier 跑赢市场且模拟盈利",
            "passed": c2_pass,
            "current": (
                f"Brier {float(brier_m):.4f} vs 市场 {float(brier_mkt):.4f} · 已实现 ${realized:+.2f}"
                if (isinstance(brier_m, (int, float)) and isinstance(brier_mkt, (int, float)))
                else f"待结算 · 已实现 ${realized:+.2f}"
            ),
            "required": "Brier_model < Brier_market 且 Realized PnL > $0",
            "detail": "只有概率校准真能长期打赢 Polymarket 市场共识才具备正期望实盘资格",
        },
        {
            "id": "vault_mfa_key",
            "title": "PrismVault MFA 金库与 Polygon 私钥托管",
            "passed": c3_pass,
            "current": (
                "金库已解封 · 私钥已托管"
                if c3_pass
                else ("金库已解封 · 尚未录入 polymarket_private_key" if v_unsealed else ("金库已封存" if v_enrolled else "金库未初始化"))
            ),
            "required": "MFA 金库已解封 + 私钥加密托管于 SovereignVault",
            "detail": "polymarket_private_key 已纳入 LIVE_TRADING_SECRET_KEYS，封存/急停自动内存原地清零",
        },
        {
            "id": "risk_circuit",
            "title": "急停开关与单日亏损熔断护栏",
            "passed": c4_pass,
            "current": (
                "风控绿灯正常"
                if c4_pass
                else (
                    "KILL_SWITCH 已激活"
                    if kill_active
                    else ("金库处于急停锁死状态" if vault_emergency else "单日亏损熔断已触发")
                )
            ),
            "required": "KILL_SWITCH 与金库急停均解除 且 未触及单日熔断线",
            "detail": "急停、金库急停锁死或超日亏上限时立即物理阻断全部实盘签署与广播",
        },
        {
            "id": "maker_order_cap",
            "title": "Maker Post-Only 与单笔硬上限 ($50)",
            "passed": c5_pass,
            "current": f"${stk:.2f} / 笔 · {'Post-Only Maker' if post_only else '非 Maker 拦截'}",
            "required": f"<= ${PREDICTION_LIVE_SINGLE_ORDER_CAP_USD:.0f}/笔 且强制 Post-Only 挂单",
            "detail": "强制挂单做市赚取点差与返佣，严禁市价盲扫吃滑点",
        },
    ]
    passed_n = sum(1 for c in checks if c["passed"])
    live_unlocked = passed_n == len(checks)
    return {
        "live_unlocked": live_unlocked,
        "passed_count": passed_n,
        "total_checks": len(checks),
        "progress_pct": round(min(100.0, (n_brier / LIVE_REQUIRED_BRIER_SAMPLES) * 100.0), 1),
        "single_order_cap_usd": PREDICTION_LIVE_SINGLE_ORDER_CAP_USD,
        "checks": checks,
        "summary": (
            "5 重实盘安全门禁已全部达标，可启用 Maker Post-Only 小额实盘"
            if live_unlocked
            else f"实盘门禁锁定中（已通过 {passed_n}/{len(checks)} 项，当前安全运行于模拟盘 + EIP-712 演练预览模式）"
        ),
    }


def preview_or_submit_clob_maker_order(
    *,
    token_id: str,
    side: str = "BUY",
    best_bid: float = 0.49,
    best_ask: float = 0.51,
    stake_usd: float = 10.0,
    neg_risk: bool = False,
    post_only: bool = True,
    dry_run: bool = True,
    ledger_state: dict[str, Any] | None = None,
    auto_status: dict[str, Any] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    ledger_path: Path | None = None,
    status_path: Path | None = None,
) -> dict[str, Any]:
    """生成 Maker Post-Only EIP-712 结构化限价单预览，或在高阶门禁全通过后执行严格风控实盘签署。"""
    maker_q = compute_maker_post_only_price(best_bid=best_bid, best_ask=best_ask, side=side)
    gate = evaluate_prediction_live_gate(
        ledger_state=ledger_state,
        auto_status=auto_status,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        ledger_path=ledger_path,
        status_path=status_path,
        stake_usd=stake_usd,
        post_only=post_only,
    )
    eip = build_clob_eip712_order_typed_data(
        token_id=token_id,
        side=side,
        limit_price=maker_q["maker_limit_price"],
        stake_usd=stake_usd,
        neg_risk=neg_risk,
    )

    if dry_run:
        return {
            "ok": True,
            "mode": "DRY_RUN_PREVIEW",
            "gate": gate,
            "maker_quote": maker_q,
            "eip712": eip,
            "message": (
                f"已生成 EIP-712 Maker Post-Only 演练单（限价 {maker_q['maker_limit_price']*100:.1f}¢ · "
                f"预计节省滑点 {maker_q['estimated_slippage_saved_bps']:.0f}bps · 未向链上广播）"
            ),
        }

    # 非 dry_run：严格强制 5 重实盘安全门禁，任何一项未达标即刻拒单
    if not gate["live_unlocked"]:
        failed_titles = [c["title"] for c in gate["checks"] if not c["passed"]]
        return {
            "ok": False,
            "code": "LIVE_GATE_BLOCKED",
            "mode": "BLOCKED",
            "gate": gate,
            "maker_quote": maker_q,
            "eip712": eip,
            "error": f"实盘门禁拦截：尚未满足全部 5 重安全条件（未通过：{', '.join(failed_titles)}）",
        }

    # 5 重门禁全部通过时，检查可选的 eth_account 签名库
    try:
        from eth_account import Account  # type: ignore[import-not-found]
        from eth_account.messages import encode_typed_data  # type: ignore[import-not-found]
    except ImportError:
        return {
            "ok": False,
            "code": "ETH_SIGNER_NOT_INSTALLED",
            "mode": "READY_NEEDS_SIGNER",
            "gate": gate,
            "maker_quote": maker_q,
            "eip712": eip,
            "error": "5 重实盘门禁已全部通过，但当前环境未安装 eth-account EIP-712 签名库（可执行 pip install eth-account 启用真实离线签署）",
        }

    pk = get_secret("polymarket_private_key", env_var="POLYMARKET_PRIVATE_KEY", path=secrets_path)
    acct = Account.from_key(pk)
    signed_eip = build_clob_eip712_order_typed_data(
        token_id=token_id,
        side=side,
        limit_price=maker_q["maker_limit_price"],
        stake_usd=stake_usd,
        maker_address=acct.address,
        neg_risk=neg_risk,
    )
    signable = encode_typed_data(full_message=signed_eip["typed_data"])
    signed = Account.sign_message(signable, private_key=pk)
    return {
        "ok": True,
        "mode": "SIGNED_READY_TO_POST",
        "gate": gate,
        "maker_quote": maker_q,
        "eip712": signed_eip,
        "signer_address": acct.address,
        "signature_prefix": str(signed.signature.hex())[:18] + "...",
        "message": "已完成 5 重门禁校验与本地 EIP-712 离线签名（安全模式未自动链上广播）",
    }
