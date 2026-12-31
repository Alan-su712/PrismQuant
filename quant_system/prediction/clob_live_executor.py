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
import math
import random
import re
import secrets
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP
from pathlib import Path
from typing import Any

from quant_system.engine.runner import is_kill_switch_active
from quant_system.paths import PREDICTION_SLOW_LP_STATE_PATH
from quant_system.prediction.auto_runner import compute_loss_streak_guard, load_prediction_auto_status
from quant_system.prediction.calibration_engine import (
    DEFAULT_MAX_BOOK_AGE_SEC,
    compute_online_brier_guard,
    compute_paired_skill_significance as grouped_skill,
    conflicting_markets,
    official_binary_evidence,
)
from quant_system.prediction.prediction_ledger import (
    DIRECTIONAL_PILLARS,
    infer_record_pillar,
    load_prediction_paper_ledger,
    summarize_ledger_by_pillar,
    verified_pillar_events,
    visible_strategy_pnl,
)
from quant_system.prediction.slow_lp_maker import load_slow_lp_state
from quant_system.runtime_config import RuntimeConfigConflict, UserRuntimeConfig, load_runtime_config
from quant_system.secrets_store import get_secret, get_vault_for_secrets_path

POLYGON_CHAIN_ID = 137
POLYMARKET_CTF_EXCHANGE = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"
POLYMARKET_NEG_RISK_EXCHANGE = "0xC5d563A36AE78145C45a50134d48A1215220f80a"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
LIVE_REQUIRED_BRIER_SAMPLES = 100
USDC_DECIMALS = 1_000_000
# 不可被任何用户配置覆写的预测实盘硬性风控上限常量
HARD_SINGLE_ORDER_CAP_USD: float = 50.0
DEFAULT_MAX_TOTAL_OPEN_EXPOSURE_USD: float = 200.0
DEFAULT_MAX_PRICE_DEVIATION_BPS: float = 500.0
SIGNATURE_TYPE_EOA = 0
SIGNATURE_TYPE_POLY_PROXY = 1
SIGNATURE_TYPE_GNOSIS_SAFE = 2
VALID_SIGNATURE_TYPES: frozenset[int] = frozenset({
    SIGNATURE_TYPE_EOA,
    SIGNATURE_TYPE_POLY_PROXY,
    SIGNATURE_TYPE_GNOSIS_SAFE,
})
_EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_ALLOWED_LIMIT_ORDER_TYPES: frozenset[str] = frozenset({"LIMIT", "POST_ONLY", "GTC", "GTD"})


def _parse_finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _validate_evm_address(addr: Any, *, field_name: str = "maker_address", allow_zero: bool = False) -> str:
    """严格校验 EVM 地址：必须为合法 40 位十六进制 0x 地址，绝不静默降级为 ZERO_ADDRESS。"""
    clean = str(addr or "").strip()
    if not _EVM_ADDRESS_RE.match(clean):
        raise ValueError(f"非法 {field_name}（必须为 0x + 40 位十六进制 EVM 地址）: {clean!r}")
    if (not allow_zero) and clean.lower() == ZERO_ADDRESS.lower():
        raise ValueError(f"禁止使用零地址作为实盘签名 {field_name}: {ZERO_ADDRESS}")
    return clean


def _load_polymarket_private_key_secure(
    *,
    secrets_path: Path | None = None,
    allow_env_key_for_test: bool = False,
) -> tuple[str, bool, dict[str, Any]]:
    """安全加载 Polygon 私钥：默认禁止未启用 PrismVault 时静默回退明文环境变量 POLYMARKET_PRIVATE_KEY。"""
    vault = get_vault_for_secrets_path(secrets_path)
    v_enrolled = bool(vault.is_enrolled())
    v_status = vault.status() if v_enrolled else {"sealed": False, "masked_keys": {}}
    if v_enrolled:
        pk = get_secret("polymarket_private_key", env_var=None, path=secrets_path)
    else:
        env_var = "POLYMARKET_PRIVATE_KEY" if allow_env_key_for_test else None
        pk = get_secret("polymarket_private_key", env_var=env_var, path=secrets_path)
    return str(pk or "").strip(), v_enrolled, v_status


def _tick_decimals_from_size(tick_size: float) -> tuple[Decimal, int]:
    """根据动态 tick_size 解析精确 Decimal 步长与价格小数位数。"""
    t_f = _parse_finite_float(tick_size)
    if t_f is None or not (0.0001 <= t_f <= 0.1):
        raise ValueError(f"非法 CLOB tick_size（需在 [0.0001, 0.1] 之间）: {tick_size!r}")
    try:
        tick_dec = Decimal(str(t_f)).normalize()
    except InvalidOperation as err:
        raise ValueError(f"无法解析 tick_size: {tick_size!r}") from err
    if tick_dec <= 0:
        raise ValueError(f"tick_size 必须为正数: {tick_size!r}")
    exp = tick_dec.as_tuple().exponent
    decimals = max(1, min(4, -int(exp) if isinstance(exp, int) and exp < 0 else 2))
    return tick_dec, decimals


def _quantize_clob_order_amounts(
    *,
    limit_price: float,
    stake_usd: float,
    side: str,
    tick_size: float = 0.01,
) -> dict[str, Any]:
    """按动态 tick_size 与 Polymarket CLOB USDC/shares 精度量化 makerAmount / takerAmount。"""
    px_f = _parse_finite_float(limit_price)
    stake_f = _parse_finite_float(stake_usd)
    if px_f is None or not (0.001 <= px_f <= 0.999):
        raise ValueError(f"非法限价 limit_price（需有限且在 [0.001, 0.999]）: {limit_price!r}")
    if stake_f is None or not (0.0 < stake_f <= HARD_SINGLE_ORDER_CAP_USD):
        raise ValueError(
            f"非法单笔金额 stake_usd（需有限且落在 (0, ${HARD_SINGLE_ORDER_CAP_USD:.2f}]）: {stake_usd!r}"
        )
    tick_dec, price_decimals = _tick_decimals_from_size(tick_size)
    s = str(side or "BUY").strip().upper()
    if s not in {"BUY", "SELL"}:
        raise ValueError(f"非法方向 side（仅支持 BUY/SELL）: {side!r}")

    raw_px = Decimal(str(px_f))
    # BUY 向下对齐 tick（防抬价吃单），SELL 向上对齐 tick（防砸价吃单）
    if s == "BUY":
        ticks_n = (raw_px / tick_dec).to_integral_value(rounding=ROUND_DOWN)
    else:
        ticks_n = (raw_px / tick_dec).to_integral_value(rounding=ROUND_UP)
    px_dec = ticks_n * tick_dec
    min_px = max(tick_dec, Decimal("0.001"))
    max_px = min(Decimal("1") - tick_dec, Decimal("0.999"))
    if px_dec < min_px:
        px_dec = min_px
    if px_dec > max_px:
        px_dec = max_px
    px_quant = Decimal("1").scaleb(-price_decimals)
    px_dec = px_dec.quantize(px_quant, rounding=ROUND_DOWN)

    stake_dec = Decimal(str(stake_f))
    # Polymarket CTF Exchange shares 精度为 2 位小数（0.01 份步长），USDC 金额精度最多 price_decimals + 2 <= 6 位
    size_quant = Decimal("0.01")
    shares_dec = (stake_dec / px_dec).quantize(size_quant, rounding=ROUND_DOWN)
    if shares_dec <= 0:
        raise ValueError("量化后下单份额 <= 0，请增大金额或调整限价")

    amount_decimals = min(6, price_decimals + 2)
    usdc_quant = Decimal("1").scaleb(-amount_decimals)
    usdc_dec = (shares_dec * px_dec).quantize(usdc_quant, rounding=ROUND_DOWN)
    if usdc_dec <= 0 or usdc_dec > Decimal(str(HARD_SINGLE_ORDER_CAP_USD)):
        raise ValueError(f"量化后 USDC 金额越界: {usdc_dec}")

    scale = Decimal(USDC_DECIMALS)
    usdc_atomic = int((usdc_dec * scale).to_integral_value(rounding=ROUND_DOWN))
    shares_atomic = int((shares_dec * scale).to_integral_value(rounding=ROUND_DOWN))
    if usdc_atomic <= 0 or shares_atomic <= 0:
        raise ValueError("量化后原子金额 <= 0")

    side_int = 0 if s == "BUY" else 1
    maker_amt = usdc_atomic if side_int == 0 else shares_atomic
    taker_amt = shares_atomic if side_int == 0 else usdc_atomic
    return {
        "side": s,
        "side_int": side_int,
        "tick_size": float(tick_dec),
        "price_decimals": price_decimals,
        "limit_price": float(px_dec),
        "stake_usd": float(usdc_dec),
        "shares": float(shares_dec),
        "maker_amount": maker_amt,
        "taker_amount": taker_amt,
    }


def compute_paired_skill_significance(
    rows: list[dict[str, Any]],
    *,
    n_boot: int = 400,
    seed: int = 42,
    strategy_pillar: str | None = None,
) -> dict[str, Any]:
    """实盘要求事件独立、证据完整，原逐笔不显著的样本不能因去重获准。"""
    accepted = []
    invalid = 0
    for row in rows:
        if not isinstance(row, dict):
            invalid += 1
            continue
        if row.get("model_brier") is None and row.get("market_brier") is None:
            continue
        if infer_record_pillar(row) not in DIRECTIONAL_PILLARS:
            continue
        if not official_binary_evidence(row):
            if not strategy_pillar or infer_record_pillar(row) == strategy_pillar:
                invalid += 1
            continue
        accepted.append(row)
    conflicts = conflicting_markets(accepted)
    if strategy_pillar:
        accepted = [row for row in accepted if infer_record_pillar(row) == strategy_pillar]
    if conflicts:
        clean = [row for row in accepted if str(row["market_id"]).strip() not in conflicts]
        invalid += len(accepted) - len(clean)
        accepted = clean
    sig = grouped_skill(accepted, n_boot=n_boot, seed=seed)
    sig["invalid_rows"] += invalid
    if len({r["strategy_pillar"] for r in accepted}) != 1:
        sig["significant_outperform"] = False
    if sig["invalid_rows"] or sig["anonymous_clusters"]:
        sig["significant_outperform"] = False
    if sig["significant_outperform"] and sig["n_slices"] > sig["n"]:
        # 旧门槛只作额外否决，独立样本数始终取聚簇结果。
        diffs = [
            float(r["model_brier"]) - float(r["market_brier"])
            for r in accepted
        ]
        n = len(diffs)
        rng = random.Random(seed)
        iters = max(100, int(n_boot))
        boots = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(iters))
        sig["significant_outperform"] = boots[int(0.975 * iters)] < 0.0
    return sig


def compute_maker_post_only_price(
    *,
    best_bid: float,
    best_ask: float,
    side: str = "BUY",
    tick: float = 0.01,
) -> dict[str, Any]:
    """计算严格不成交于对手盘的 Maker Post-Only 挂单价格与预计节省滑点（bps）。"""
    bid_f = _parse_finite_float(best_bid)
    ask_f = _parse_finite_float(best_ask)
    tick_f = _parse_finite_float(tick)
    if bid_f is None or ask_f is None or tick_f is None:
        raise ValueError("best_bid / best_ask / tick 必须为有限实数")
    if not (0.0001 <= tick_f <= 0.1):
        raise ValueError(f"非法 tick 步长: {tick_f}")
    if not (0.001 <= bid_f < ask_f <= 0.999):
        raise ValueError(f"非法或交叉盘口: best_bid={bid_f}, best_ask={ask_f}")

    bid = max(tick_f, min(1.0 - 2.0 * tick_f, bid_f))
    ask = max(bid + tick_f, min(1.0 - tick_f, ask_f))
    spread = max(tick_f, round(ask - bid, 6))
    s = str(side or "BUY").strip().upper()
    if s not in {"BUY", "SELL"}:
        raise ValueError(f"非法方向 side: {side!r}")

    if s == "BUY":
        # 若买卖价差 >= 2 tick，向前加 1 tick 排在买一最前但仍严格低于卖一确保 Post-Only 不吃单
        limit_px = round(bid + tick_f, 4) if spread >= (2.0 * tick_f - 1e-9) else round(bid, 4)
        limit_px = max(tick_f, min(round(ask - tick_f, 4), limit_px))
        saved_bps = round(((ask - limit_px) / max(0.01, ask)) * 10_000.0, 1)
    else:
        limit_px = round(ask - tick_f, 4) if spread >= (2.0 * tick_f - 1e-9) else round(ask, 4)
        limit_px = min(1.0 - tick_f, max(round(bid + tick_f, 4), limit_px))
        saved_bps = round(((limit_px - bid) / max(0.01, bid)) * 10_000.0, 1)

    return {
        "side": s,
        "post_only": True,
        "tick_size": tick_f,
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
    maker_address: str = "",
    signer_address: str | None = None,
    neg_risk: bool = False,
    fee_rate_bps: int | None = None,
    signature_type: int = SIGNATURE_TYPE_EOA,
    tick_size: float = 0.01,
    clob_client: Any | None = None,
    allow_zero_address_preview: bool = False,
    expiration_seconds: int = 240,
    nonce: int = 0,
    salt: int | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """按 Polymarket Polygon CTF Exchange 官方 EIP-712 规范构造结构化限价单载荷（零私钥外泄）。

    安全强化：
    - 非法 maker_address / signer_address 立即抛 ValueError 拒签，绝不静默降级 ZERO_ADDRESS；
    - 支持 signature_type ∈ {0=EOA, 1=PolyProxy, 2=GnosisSafe}；
    - 支持接入 clob_client.fetch_clob_fee_rate_bps(token_id) 动态费率；
    - 按动态 tick_size 与 CLOB USDC/shares 精度量化 makerAmount / takerAmount。
    """
    if isinstance(signature_type, bool) or not isinstance(signature_type, int) or signature_type not in VALID_SIGNATURE_TYPES:
        raise ValueError(f"非法 signature_type（仅支持 0=EOA / 1=PolyProxy / 2=GnosisSafe）: {signature_type!r}")

    clean_maker_in = str(maker_address or "").strip()
    if allow_zero_address_preview and not clean_maker_in:
        clean_maker = ZERO_ADDRESS
    else:
        clean_maker = _validate_evm_address(
            clean_maker_in,
            field_name="maker_address",
            allow_zero=bool(allow_zero_address_preview),
        )

    if signer_address is None or not str(signer_address).strip():
        clean_signer = clean_maker
    else:
        clean_signer = _validate_evm_address(
            signer_address,
            field_name="signer_address",
            allow_zero=bool(allow_zero_address_preview),
        )

    resolved_fee_bps: int
    fee_source: str
    if fee_rate_bps is not None:
        if isinstance(fee_rate_bps, bool):
            raise ValueError("fee_rate_bps 不能为布尔值")
        fee_f = _parse_finite_float(fee_rate_bps)
        if fee_f is None or fee_f < 0 or fee_f > 10_000:
            raise ValueError(f"非法 fee_rate_bps: {fee_rate_bps!r}")
        resolved_fee_bps = int(round(fee_f))
        fee_source = "explicit"
    elif clob_client is not None and callable(getattr(clob_client, "fetch_clob_fee_rate_bps", None)):
        fetched = clob_client.fetch_clob_fee_rate_bps(str(token_id or "").strip())
        if fetched is None or int(fetched) < 0:
            raise ValueError(f"无法从 CLOB 获取 token_id={token_id!r} 的有效 fee_rate_bps")
        resolved_fee_bps = int(fetched)
        fee_source = "clob_api"
    else:
        resolved_fee_bps = 0
        fee_source = "default_preview"

    quant = _quantize_clob_order_amounts(
        limit_price=limit_price,
        stake_usd=stake_usd,
        side=side,
        tick_size=tick_size,
    )

    cur_ts = int(now_ts if now_ts is not None else time.time())
    exp_ts = cur_ts + max(30, min(86_400, int(expiration_seconds)))
    order_salt = int(salt if salt is not None else secrets.randbits(48))
    verifying_contract = POLYMARKET_NEG_RISK_EXCHANGE if neg_risk else POLYMARKET_CTF_EXCHANGE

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
            "maker": clean_maker,
            "signer": clean_signer,
            "taker": ZERO_ADDRESS,
            "tokenId": str(token_id or "0"),
            "makerAmount": str(quant["maker_amount"]),
            "takerAmount": str(quant["taker_amount"]),
            "expiration": str(exp_ts),
            "nonce": str(max(0, int(nonce))),
            "feeRateBps": str(resolved_fee_bps),
            "side": quant["side_int"],
            "signatureType": signature_type,
        },
    }
    canonical = json.dumps(typed_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = "0x" + hashlib.sha256(canonical).hexdigest()
    return {
        "typed_data": typed_data,
        "payload_sha256": digest,
        "summary": {
            "side": quant["side"],
            "post_only": True,
            "tick_size": quant["tick_size"],
            "limit_price": round(quant["limit_price"], quant["price_decimals"]),
            "stake_usd": round(quant["stake_usd"], 4),
            "shares": round(quant["shares"], 4),
            "fee_rate_bps": resolved_fee_bps,
            "fee_rate_source": fee_source,
            "signature_type": signature_type,
            "chain_id": POLYGON_CHAIN_ID,
            "verifying_contract": verifying_contract,
            "expiration_utc": datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat(timespec="seconds"),
        },
    }


def _daily_loss_clear(ledger: dict, auto: dict, cfg: UserRuntimeConfig, now: datetime) -> bool:
    """按自动模拟同一口径重算当日盈亏，旧状态中的未熔断标记不能覆盖账本。"""
    capital = ledger.get("initial_capital_usd")
    limit = cfg.prediction_daily_loss_cap_pct
    if (ledger.get("venue") != "polymarket_paper" or not ledger.get("updated_utc")
            or type(capital) not in (float, int) or not 0 < capital < math.inf
            or type(limit) not in (float, int) or not 0 < limit <= 100
            or type(ledger.get("unrealized_pnl_usd")) not in (int, float)):
        return False
    try:
        risk = compute_loss_streak_guard(ledger, now=now, init_cap=capital)
        if not risk["evidence_valid"]:
            return False
        total = math.fsum(row["pnl_usd"] for key in ("settled", "settled_arb_baskets")
                          for row in ledger.get(key, []))
        # 未独立核价的浮盈不得抵消止损，已报出的亏损同样有否决权。
        threshold = -capital * (limit / 100)
        observed = auto.get("daily_pnl_usd", risk["daily_pnl_usd"])
        return (round(total, 2) == ledger.get("realized_pnl_usd")
                and type(observed) in (int, float) and threshold < observed < math.inf
                and round(risk["daily_pnl_usd"] - max(0., ledger["unrealized_pnl_usd"]), 2) > threshold)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def evaluate_prediction_live_gate(
    *,
    ledger_state: dict[str, Any] | None = None,
    auto_status: dict[str, Any] | None = None,
    cfg: UserRuntimeConfig | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    ledger_path: Path | None = None,
    status_path: Path | None = None,
    kill_switch_path: Path | None = None,
    stake_usd: float = 10.0,
    post_only: bool = True,
    provider: str | None = None,
    allow_env_key_for_test: bool = False,
) -> dict[str, Any]:
    """模拟盘资格预检。保留旧开关使用的 live_unlocked 字段，资金操作还须独立核验授权和实盘敞口。"""
    rt_cfg = cfg or load_runtime_config(runtime_config_path)
    raw_prov = provider if provider is not None else getattr(rt_cfg, "prediction_live_provider", "polymarket")
    active_provider = str(raw_prov or "").strip().lower()
    lg = ledger_state if ledger_state is not None else load_prediction_paper_ledger(
        path=ledger_path,
        initial_capital=rt_cfg.prediction_paper_capital_usd,
    )
    auto = auto_status if auto_status is not None else load_prediction_auto_status(path=status_path, cfg=rt_cfg)

    mode = getattr(rt_cfg, "prediction_alpha_mode", "")
    pillar = {"legacy_5m_twap": "LEGACY_5M", "route_a_multi_alpha": "DERIBIT_SURFACE"}.get(mode)
    # 请求渠道、自动入口和到期裁决必须属于同一条链路。其他渠道没有同源证据时保持锁定。
    settled = list(lg.get("settled") or [])
    now = datetime.now(timezone.utc)
    groups, duplicates = (verified_pillar_events(lg, pillar, now)
                          if active_provider == "polymarket" and pillar else ([], set()))
    selected = [row for group in groups for row in group]
    strategy_rows = [r for r in settled if isinstance(r, dict) and infer_record_pillar(r) == pillar]
    strategy_net, gate_net = visible_strategy_pnl(strategy_rows, selected, now)
    net_display = (f"同策略净额 {strategy_net:+.2f} 美元 · 准入保守估计 {gate_net:+.2f} 美元"
                   if strategy_net is not None and gate_net is not None else "同策略净额待核验")
    if duplicates:
        settled = [r for r in settled if not (isinstance(r, dict) and infer_record_pillar(r) == pillar
                   and str(r.get("event_id")).strip() in duplicates)]
    sig = compute_paired_skill_significance(settled if selected else [], strategy_pillar=pillar)
    n_brier = len(groups)
    sig["duplicate_events"] = len(duplicates)
    if duplicates or sig["n"] - sig["anonymous_clusters"] != n_brier:
        sig["significant_outperform"] = False
    brier_m, brier_mkt = sig["model_brier_mean"], sig["market_brier_mean"]
    total = lg.get("realized_pnl_usd")
    whole_ledger_pnl = _parse_finite_float(total) if type(total) in (float, int) else None
    profits = [_parse_finite_float(r.get("pnl_usd")) for r in selected]
    realized = round(math.fsum(profits), 2) if None not in profits else 0.0
    guard = compute_online_brier_guard(lg if selected else {}, as_of_utc=now, strategy_pillar=pillar)
    recent_scale = _parse_finite_float(guard.get("kelly_scale_mult"))
    reported_scale = _parse_finite_float(auto.get("brier_kelly_mult", 1.0))
    calibration_halted = bool(
        guard.get("circuit_breaker_tripped") or guard.get("status") == "CIRCUIT_BREAKER_HALT"
        or recent_scale is None or recent_scale <= 0 or reported_scale is None or reported_scale <= 0
        or auto.get("brier_guard_status") == "CIRCUIT_BREAKER_HALT" or auto.get("circuit_breaker_tripped")
    )
    rf_pct = _parse_finite_float(getattr(rt_cfg, "prediction_risk_free_rate_pct", 4.5)) or 4.5
    slow_lp_st = load_slow_lp_state(PREDICTION_SLOW_LP_STATE_PATH)
    pillar_breakdown = summarize_ledger_by_pillar(
        lg,
        risk_free_apy_pct=rf_pct,
        slow_lp_state=slow_lp_st,
    )

    c1_pass = n_brier >= LIVE_REQUIRED_BRIER_SAMPLES
    c2_pass = bool(
        sig["significant_outperform"] and math.isfinite(realized) and realized > 0.0
        and strategy_net is not None and strategy_net > 0 and gate_net is not None and gate_net > 0
        and whole_ledger_pnl is not None and whole_ledger_pnl > 0.0
    )

    # 安全读取私钥：默认禁止未启用 PrismVault 时静默回退明文环境变量 POLYMARKET_PRIVATE_KEY
    pk_tmp = ""
    try:
        pk_tmp, v_enrolled, v_status = _load_polymarket_private_key_secure(
            secrets_path=secrets_path,
            allow_env_key_for_test=allow_env_key_for_test,
        )
        has_pk = bool(pk_tmp)
    finally:
        pk_tmp = ""
        del pk_tmp

    v_unsealed = bool(v_enrolled and not v_status.get("sealed", True))
    vault_ready = (not v_enrolled) or v_unsealed
    bn_env_key = "BINANCE_API_KEY" if (not v_enrolled and allow_env_key_for_test) else None
    bn_env_sec = "BINANCE_API_SECRET" if (not v_enrolled and allow_env_key_for_test) else None
    has_bn_key = bool(
        get_secret("binance_api_key", env_var=bn_env_key, path=secrets_path)
        and get_secret("binance_api_secret", env_var=bn_env_sec, path=secrets_path)
    )
    if active_provider == "binance_prediction":
        c3_pass = bool(vault_ready and has_bn_key)
        c3_title = "安全托管与币安预测 API"
        if v_enrolled:
            c3_current = (
                "金库已解封 · 币安 API 就绪"
                if c3_pass
                else ("金库已解封 · 待配置币安 API" if v_unsealed else "金库已封存")
            )
            c3_required = "金库已解封并托管币安 API"
        else:
            c3_current = "基础加密托管 · 币安 API 就绪" if has_bn_key else "基础加密模式 · 待配置币安 API"
            c3_required = "已配置币安 API（可选升级 MFA 金库）"
        c3_detail = "复用本地加密托管的 binance_api_key / binance_api_secret（需在币安后台开通 PREDICTION_TRADE 权限）"
    else:
        c3_pass = bool(vault_ready and has_pk)
        c3_title = "安全托管与 Polygon 私钥"
        if v_enrolled:
            c3_current = (
                "金库已解封 · 私钥就绪"
                if c3_pass
                else ("金库已解封 · 待录入私钥" if v_unsealed else "金库已封存")
            )
            c3_required = "金库已解封并托管私钥"
        else:
            c3_current = "基础加密托管 · 私钥就绪" if has_pk else "基础加密模式 · 待录入私钥"
            c3_required = "已录入 Polygon 私钥（禁明文环境变量回退）"
        c3_detail = "polymarket_private_key 由本机硬件加密存储或可选 PrismVault MFA 金库加密托管，实盘禁用明文环境变量回退"

    kill_active = bool(is_kill_switch_active(kill_switch_path) if kill_switch_path is not None else is_kill_switch_active())
    vault_emergency = bool(v_status.get("emergency_locked"))
    daily_halted = auto.get("daily_loss_halted") is not False or not _daily_loss_clear(lg, auto, rt_cfg, now)
    c4_pass = not (kill_active or vault_emergency or daily_halted or calibration_halted)

    stk = _parse_finite_float(stake_usd)
    raw_user_cap = getattr(rt_cfg, "prediction_max_stake_usd", HARD_SINGLE_ORDER_CAP_USD)
    configured_max_stake = _parse_finite_float(raw_user_cap)
    cap_within_hard_limit = bool(
        configured_max_stake is not None
        and 0.5 <= configured_max_stake <= HARD_SINGLE_ORDER_CAP_USD
    )
    c5_pass = bool(
        stk is not None
        and cap_within_hard_limit
        and 0.5 <= stk <= HARD_SINGLE_ORDER_CAP_USD
        and stk <= float(configured_max_stake or 0.0)
        and post_only is True
    )
    eff_cap_display = configured_max_stake if configured_max_stake is not None else float("nan")

    checks = [
        {
            "id": "brier_samples",
            "title": "模拟盘到期校准样本硬门禁",
            "advisory": False,
            "passed": c1_pass,
            "current": (
                f"{n_brier} / {LIVE_REQUIRED_BRIER_SAMPLES} 个独立事件 (功效≈{sig['required_n_est']})"
            ),
            "required": f"必须 >= {LIVE_REQUIRED_BRIER_SAMPLES} 个独立事件（功效估算 {sig['required_n_est']} 个）",
            "detail": (
                f"仅统计本渠道当前策略的官方二元到期事件，按当前 Brier 差波动，达到 95% 显著性约需 {sig['required_n_est']} 个事件"
            ),
        },
        {
            "id": "brier_outperform",
            "title": "配对显著性与模拟盈亏硬门禁",
            "advisory": False,
            "passed": c2_pass,
            "current": (
                f"Brier {float(brier_m):.4f} vs 市场 {float(brier_mkt):.4f} (CI上界 {sig['ci95_high']:+.4f}) · {net_display}"
                if (isinstance(brier_m, (int, float)) and isinstance(brier_mkt, (int, float)) and sig["ci95_high"] is not None)
                else f"待结算 · {net_display}"
            ),
            "required": "CI95 上界 < 0，同策略净额、剔除未核验盈利后的保守估计和总账净额均 > 0",
            "detail": (
                f"配对 Bootstrap p={sig['p_value']:.3f}，95% CI [{sig['ci95_low']:+.4f}, {sig['ci95_high']:+.4f}]（上界<0才算显著优胜）"
                if sig["ci95_low"] is not None and sig["ci95_high"] is not None
                else "硬性准入指标：等待足够方向性到期样本完成配对检验"
            ),
        },
        {
            "id": "vault_mfa_key",
            "title": c3_title,
            "advisory": False,
            "passed": c3_pass,
            "current": c3_current,
            "required": c3_required,
            "detail": c3_detail,
        },
        {
            "id": "risk_circuit",
            "title": "急停开关、单日回撤和近期校准熔断",
            "advisory": False,
            "passed": c4_pass,
            "current": (
                "运行正常"
                if c4_pass
                else (
                    "KILL_SWITCH 已激活"
                    if kill_active
                    else "金库急停锁死" if vault_emergency else "单日回撤已触限或账本无法核实" if daily_halted
                    else "近期校准熔断或仓位乘数无效"
                )
            ),
            "required": "未处于急停或熔断状态",
            "detail": "急停、单日回撤、近期校准熔断或仓位乘数非正时禁止开仓",
        },
        {
            "id": "maker_order_cap",
            "title": "Maker 限价与单笔 $50 硬上限",
            "advisory": False,
            "passed": c5_pass,
            "current": (
                f"配置上限 ${eff_cap_display:,.2f} / 硬顶 ${HARD_SINGLE_ORDER_CAP_USD:,.0f} · "
                f"{'Post-Only Maker' if post_only else '非 Post-Only'}"
                if math.isfinite(eff_cap_display)
                else f"非法配置上限 · 硬顶 ${HARD_SINGLE_ORDER_CAP_USD:,.0f}"
            ),
            "required": f"配置上限与单笔金额均须 <= ${HARD_SINGLE_ORDER_CAP_USD:,.0f} 且 Post-Only Maker",
            "detail": f"硬性单笔风控封顶 ${HARD_SINGLE_ORDER_CAP_USD:,.0f}（不可被用户配置覆写），强制 Maker Post-Only 禁市价盲扫",
        },
    ]
    passed_n = sum(1 for c in checks if c["passed"])
    security_passed = bool(c3_pass and c4_pass)
    live_unlocked = passed_n == len(checks)
    return {
        "provider": active_provider,
        "has_polymarket_key": has_pk,
        "has_binance_keys": has_bn_key,
        "vault_enrolled": v_enrolled,
        "vault_unsealed": v_unsealed,
        "live_unlocked": live_unlocked,
        "preflight_only": True,
        "live_exposure_verified": False,
        "all_passed": live_unlocked,
        "security_passed": security_passed,
        "passed_count": passed_n,
        "total_checks": len(checks),
        "progress_pct": round(min(100.0, (n_brier / LIVE_REQUIRED_BRIER_SAMPLES) * 100.0), 1),
        "single_order_cap_usd": min(
            HARD_SINGLE_ORDER_CAP_USD,
            configured_max_stake if (configured_max_stake is not None and configured_max_stake > 0.0) else HARD_SINGLE_ORDER_CAP_USD,
        ),
        "configured_max_stake_usd": configured_max_stake,
        "hard_single_order_cap_usd": HARD_SINGLE_ORDER_CAP_USD,
        "significance": sig,
        "strategy_realized_pnl_usd": strategy_net,
        "conservative_gate_pnl_usd": gate_net,
        "pillar_breakdown": pillar_breakdown,
        "checks": checks,
        "summary": (
            "模拟盘资格预检已通过，实盘敞口尚未核实，禁止资金操作"
            if live_unlocked
            else f"模拟盘资格预检只通过 {passed_n}/{len(checks)} 项，禁止资金操作"
        ),
    }


def _compute_ledger_open_exposure_usd(ledger_state: dict[str, Any] | None) -> float | None:
    """模拟仓位与待裁决篮子只能增加拒绝理由，无法证明真实账户敞口。"""
    if not isinstance(ledger_state, dict):
        return None
    total = 0.0
    for group, key in (("positions", "stake_usd"), ("arb_baskets", "cost_usd")):
        rows = ledger_state.get(group)
        if not isinstance(rows, list):
            return None
        for row in rows:
            if (not isinstance(row, dict) or type(row.get(key)) not in (int, float) or not 0 < row[key] < math.inf
                    or group == "arb_baskets" and row.get("status") not in ("OPEN", "PENDING_OFFICIAL_RESOLUTION")):
                return None
            total += row[key]
    return total if math.isfinite(total) else None


def enforce_prediction_live_order_guard(
    *,
    stake_usd: float,
    order_type: str = "LIMIT",
    post_only: bool = True,
    provider: str = "polymarket",
    current_open_exposure_usd: float | None = None,
    max_total_open_exposure_usd: float = DEFAULT_MAX_TOTAL_OPEN_EXPOSURE_USD,
    ledger_state: dict[str, Any] | None = None,
    auto_status: dict[str, Any] | None = None,
    cfg: UserRuntimeConfig | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    ledger_path: Path | None = None,
    status_path: Path | None = None,
    kill_switch_path: Path | None = None,
    allow_env_key_for_test: bool = False,
) -> dict[str, Any]:
    """唯一不可绕过预测实盘风控闸口（覆盖 Polymarket CLOB 与币安预测双轨）。

    校验链路（Fail-Closed）：
    1. 全数值入参 math.isfinite() 校验；
    2. 严禁 MARKET 市价单与非 Post-Only 盲扫；
    3. 0 < stake_usd <= HARD_SINGLE_ORDER_CAP_USD ($50 硬红线，不可被用户配置覆写)；
    4. KILL_SWITCH 未激活；
    5. evaluate_prediction_live_gate()["live_unlocked"] is True（5 项全过）；
    6. 总在途敞口（含本次下单）不超限。须有同渠道授权且模拟自动已关闭。
    7. 当前没有独立实盘敞口回执，不能凭调用方提供的数字放行。
    """
    stk = _parse_finite_float(stake_usd)
    max_exp = _parse_finite_float(max_total_open_exposure_usd)
    if stk is None or max_exp is None or max_exp <= 0.0:
        return {
            "ok": False,
            "code": "NON_FINITE_ORDER_PARAM",
            "error": "实盘风控拦截：下单金额与总敞口上限必须为有限正数",
        }

    norm_type = str(order_type or "").strip().upper()
    if norm_type == "MARKET" or norm_type not in _ALLOWED_LIMIT_ORDER_TYPES or post_only is not True:
        return {
            "ok": False,
            "code": "MARKET_ORDER_FORBIDDEN",
            "error": f"实盘风控拦截：严禁市价单或非 Post-Only 委托（order_type={norm_type or 'EMPTY'}, post_only={bool(post_only)}）",
        }

    if not (0.0 < stk <= HARD_SINGLE_ORDER_CAP_USD):
        return {
            "ok": False,
            "code": "SINGLE_ORDER_CAP_EXCEEDED",
            "error": f"实盘风控拦截：单笔金额 ${stk:.2f} 超出不可覆写硬上限 (0, ${HARD_SINGLE_ORDER_CAP_USD:.2f}]",
        }

    kill_active = bool(is_kill_switch_active(kill_switch_path) if kill_switch_path is not None else is_kill_switch_active())
    if kill_active:
        return {
            "ok": False,
            "code": "KILL_SWITCH_ACTIVE",
            "error": "实盘风控拦截：全局 KILL_SWITCH 已激活，禁止一切预测实盘委托",
        }

    try:
        rt_cfg = cfg or load_runtime_config(runtime_config_path, strict_prediction=True)
    except RuntimeConfigConflict:
        return {"ok": False, "code": "LIVE_AUTHORIZATION_INVALID", "error": "预测实盘授权配置无法核实"}
    auto = auto_status if auto_status is not None else load_prediction_auto_status(path=status_path, cfg=rt_cfg)
    lg = ledger_state if ledger_state is not None else load_prediction_paper_ledger(
        path=ledger_path,
        initial_capital=rt_cfg.prediction_paper_capital_usd,
    )

    gate = evaluate_prediction_live_gate(
        ledger_state=lg,
        auto_status=auto,
        cfg=rt_cfg,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        ledger_path=ledger_path,
        status_path=status_path,
        kill_switch_path=kill_switch_path,
        stake_usd=stk,
        post_only=post_only,
        provider=provider,
        allow_env_key_for_test=allow_env_key_for_test,
    )
    if gate.get("live_unlocked") is not True:
        failed_titles = [c["title"] for c in gate.get("checks") or [] if not c.get("passed")]
        return {
            "ok": False,
            "code": "LIVE_GATE_BLOCKED",
            "gate": gate,
            "error": f"实盘门禁拦截：尚未满足全部 5 重安全条件（未通过：{', '.join(failed_titles)}）",
        }

    max_exp = min(max_exp, DEFAULT_MAX_TOTAL_OPEN_EXPOSURE_USD)
    open_exp = _compute_ledger_open_exposure_usd(lg)
    reported = _parse_finite_float(current_open_exposure_usd) if current_open_exposure_usd is not None else 0.
    if open_exp is None or reported is None or reported < 0.0:
        return {
            "ok": False,
            "code": "NON_FINITE_EXPOSURE",
            "gate": gate,
            "error": "敞口金额或未结持仓状态无效，拒绝下单",
        }

    open_exp = max(open_exp, reported)
    projected_exp = open_exp + stk
    if not math.isfinite(projected_exp) or projected_exp > max_exp + 1e-9:
        return {
            "ok": False,
            "code": "TOTAL_EXPOSURE_CAP_EXCEEDED",
            "gate": gate,
            "open_exposure_usd": round(open_exp, 4),
            "projected_exposure_usd": round(projected_exp, 4),
            "max_total_open_exposure_usd": round(max_exp, 4),
            "error": f"实盘风控拦截：在途总敞口 ${projected_exp:.2f} 超出硬上限 ${max_exp:.2f}",
        }

    if (rt_cfg.prediction_live_enabled is not True or rt_cfg.prediction_auto_enabled is not False
            or provider != rt_cfg.prediction_live_provider or auto.get("running", False) is not False
            or auto.get("enabled", False) is not False):
        return {"ok": False, "code": "LIVE_AUTHORIZATION_INVALID", "gate": gate,
                "error": "预测实盘授权未开启、渠道不符或模拟自动仍在运行"}
    return {
        "ok": False,
        "code": "LIVE_EXPOSURE_UNVERIFIED",
        "error": "缺少同一实盘账户的持仓和未结委托证明，禁止签名和提交",
        "gate": gate,
    }


def _extract_book_depth_usd(order_book: dict[str, Any] | None, *, side: str) -> float | None:
    if not isinstance(order_book, dict):
        return None
    side_u = str(side or "BUY").strip().upper()
    direct_key = "ask_depth_usd" if side_u == "BUY" else "bid_depth_usd"
    direct_val = _parse_finite_float(order_book.get(direct_key))
    if direct_val is not None and direct_val >= 0.0:
        return direct_val
    levels = order_book.get("asks" if side_u == "BUY" else "bids")
    if not isinstance(levels, list) or not levels:
        return None
    total = 0.0
    for lv in levels[:5]:
        if isinstance(lv, dict):
            px = _parse_finite_float(lv.get("price"))
            sz = _parse_finite_float(lv.get("size"))
        elif isinstance(lv, (list, tuple)) and len(lv) >= 2:
            px = _parse_finite_float(lv[0])
            sz = _parse_finite_float(lv[1])
        else:
            return None
        if px is None or sz is None or px <= 0.0 or sz <= 0.0:
            return None
        total += px * sz
    return total if math.isfinite(total) else None


def preview_or_submit_clob_maker_order(
    *,
    token_id: str,
    side: str = "BUY",
    best_bid: float | None = None,
    best_ask: float | None = None,
    order_book: dict[str, Any] | None = None,
    book_fetched_at_ts: float | None = None,
    book_depth_usd: float | None = None,
    max_book_age_sec: float = DEFAULT_MAX_BOOK_AGE_SEC,
    min_book_depth_usd: float | None = None,
    reference_price: float | None = None,
    max_price_deviation_bps: float = DEFAULT_MAX_PRICE_DEVIATION_BPS,
    stake_usd: float = 10.0,
    neg_risk: bool = False,
    post_only: bool = True,
    order_type: str = "LIMIT",
    signature_type: int = SIGNATURE_TYPE_EOA,
    maker_address: str | None = None,
    tick_size: float | None = None,
    fee_rate_bps: int | None = None,
    clob_client: Any | None = None,
    dry_run: bool = True,
    allow_env_key_for_test: bool = False,
    current_open_exposure_usd: float | None = None,
    max_total_open_exposure_usd: float = DEFAULT_MAX_TOTAL_OPEN_EXPOSURE_USD,
    now_ts: float | None = None,
    ledger_state: dict[str, Any] | None = None,
    auto_status: dict[str, Any] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    ledger_path: Path | None = None,
    status_path: Path | None = None,
    kill_switch_path: Path | None = None,
) -> dict[str, Any]:
    """生成 Maker Post-Only EIP-712 结构化限价单预览，或在全量安全闸门通过后执行离线签署。

    安全红线：
    - 移除 0.49/0.51 默认假盘口，强制校验真实 L2 盘口新鲜度（<=5s）、深度与偏离护栏；
    - 实盘模式强制接入 fetch_clob_fee_rate_bps() 动态费率与统一 enforce_prediction_live_order_guard()；
    - 私钥默认禁止未启用 PrismVault 时回退明文环境变量，仅局部读取并在 finally 中立即清理引用。
    """
    cur_now = float(now_ts if now_ts is not None else time.time())
    stk_f = _parse_finite_float(stake_usd)
    if stk_f is None or not (0.0 < stk_f <= HARD_SINGLE_ORDER_CAP_USD):
        return {
            "ok": False,
            "code": "SINGLE_ORDER_CAP_EXCEEDED",
            "mode": "BLOCKED",
            "error": f"下单金额非法或超出硬上限 (0, ${HARD_SINGLE_ORDER_CAP_USD:.2f}]: {stake_usd!r}",
        }

    # 1) 解析实时 L2 盘口（严禁使用 0.49/0.51 假默认值）
    eff_book = dict(order_book) if isinstance(order_book, dict) else None

    bid_val = _parse_finite_float(best_bid if best_bid is not None else (eff_book.get("best_bid") if eff_book else None))
    ask_val = _parse_finite_float(best_ask if best_ask is not None else (eff_book.get("best_ask") if eff_book else None))
    if bid_val is None or ask_val is None or not (0.001 <= bid_val < ask_val <= 0.999):
        return {
            "ok": False,
            "code": "MISSING_OR_INVALID_ORDER_BOOK",
            "mode": "BLOCKED",
            "error": "缺少有效实时 L2 盘口（best_bid / best_ask 缺失、非有限或倒挂交叉），严禁使用假盘口下单",
        }

    # 2) 实时 L2 盘口新鲜度校验（默认 <= 5s）
    fetched_ts = _parse_finite_float(
        book_fetched_at_ts
        if book_fetched_at_ts is not None
        else (eff_book.get("fetched_at_ts") or eff_book.get("timestamp") if eff_book else None)
    )
    max_age = _parse_finite_float(max_book_age_sec)
    if max_age is None or max_age <= 0.0:
        return {"ok": False, "code": "INVALID_BOOK_AGE_CONFIG", "mode": "BLOCKED", "error": "非法盘口新鲜度阈值"}
    if not dry_run and fetched_ts is None:
        return {
            "ok": False,
            "code": "STALE_ORDER_BOOK",
            "mode": "BLOCKED",
            "error": f"实盘模式必须提供实时 L2 盘口采集时间戳并满足新鲜度 <= {max_age:.1f}s",
        }
    if fetched_ts is not None:
        age_sec = cur_now - fetched_ts
        if not math.isfinite(age_sec) or age_sec > max_age or age_sec < -2.0:
            return {
                "ok": False,
                "code": "STALE_ORDER_BOOK",
                "mode": "BLOCKED",
                "book_age_sec": round(age_sec, 3) if math.isfinite(age_sec) else None,
                "error": f"实时 L2 盘口已过期或时间戳异常（age={age_sec:.2f}s > {max_age:.1f}s），拒绝下单",
            }

    # 3) 盘口深度校验
    eff_depth = _parse_finite_float(book_depth_usd)
    if eff_depth is None and eff_book is not None:
        eff_depth = _extract_book_depth_usd(eff_book, side=side)
    req_depth = _parse_finite_float(min_book_depth_usd) if min_book_depth_usd is not None else max(10.0, stk_f)
    if req_depth is None or req_depth <= 0.0:
        req_depth = max(10.0, stk_f)
    if not dry_run and (eff_depth is None or eff_depth < req_depth):
        return {
            "ok": False,
            "code": "INSUFFICIENT_BOOK_DEPTH",
            "mode": "BLOCKED",
            "book_depth_usd": eff_depth,
            "required_depth_usd": round(req_depth, 2),
            "error": f"实盘盘口深度不足（可用 ${eff_depth or 0.0:.2f} < 最低要求 ${req_depth:.2f}）",
        }
    if dry_run and eff_depth is not None and eff_depth < req_depth:
        return {
            "ok": False,
            "code": "INSUFFICIENT_BOOK_DEPTH",
            "mode": "BLOCKED",
            "book_depth_usd": eff_depth,
            "required_depth_usd": round(req_depth, 2),
            "error": f"盘口深度不足（可用 ${eff_depth:.2f} < 最低要求 ${req_depth:.2f}）",
        }

    # 4) 动态 tick_size 与 Maker 限价计算 + 偏离护栏校验
    eff_tick = _parse_finite_float(
        tick_size if tick_size is not None else (eff_book.get("tick_size") if eff_book else 0.01)
    )
    if eff_tick is None or not (0.0001 <= eff_tick <= 0.1):
        return {"ok": False, "code": "INVALID_TICK_SIZE", "mode": "BLOCKED", "error": f"非法 tick_size: {tick_size!r}"}

    try:
        maker_q = compute_maker_post_only_price(best_bid=bid_val, best_ask=ask_val, side=side, tick=eff_tick)
    except ValueError as err:
        return {"ok": False, "code": "INVALID_MAKER_QUOTE", "mode": "BLOCKED", "error": str(err)}

    mid_px = (bid_val + ask_val) / 2.0
    spread_px = ask_val - bid_val
    max_dev_bps = _parse_finite_float(max_price_deviation_bps)
    if max_dev_bps is None or max_dev_bps <= 0.0:
        return {"ok": False, "code": "INVALID_DEVIATION_GUARD", "mode": "BLOCKED", "error": "非法价格偏离护栏阈值"}
    if spread_px > 0.25:
        return {
            "ok": False,
            "code": "PRICE_DEVIATION_EXCEEDED",
            "mode": "BLOCKED",
            "error": f"盘口买卖价差过大 ({spread_px*100:.1f}¢ > 25.0¢)，触发偏离护栏拦截",
        }
    limit_px = float(maker_q["maker_limit_price"])
    mid_dev_bps = abs(limit_px - mid_px) / max(0.01, mid_px) * 10_000.0
    if mid_dev_bps > max_dev_bps:
        return {
            "ok": False,
            "code": "PRICE_DEVIATION_EXCEEDED",
            "mode": "BLOCKED",
            "deviation_bps": round(mid_dev_bps, 1),
            "error": f"限价偏离盘口中点过大 ({mid_dev_bps:.1f}bps > {max_dev_bps:.1f}bps)",
        }
    if reference_price is not None:
        ref_f = _parse_finite_float(reference_price)
        if ref_f is None or not (0.001 <= ref_f <= 0.999):
            return {"ok": False, "code": "INVALID_REFERENCE_PRICE", "mode": "BLOCKED", "error": "参考价非法"}
        ref_dev_bps = abs(limit_px - ref_f) / max(0.01, ref_f) * 10_000.0
        if ref_dev_bps > max_dev_bps:
            return {
                "ok": False,
                "code": "PRICE_DEVIATION_EXCEEDED",
                "mode": "BLOCKED",
                "deviation_bps": round(ref_dev_bps, 1),
                "error": f"限价偏离参考价过大 ({ref_dev_bps:.1f}bps > {max_dev_bps:.1f}bps)",
            }

    # 5) 手填费率和演练默认值均未经核实。资格与敞口通过前不请求外部客户端。
    resolved_fee_bps: int | None = None
    fee_verified = False
    if fee_rate_bps is not None:
        if isinstance(fee_rate_bps, bool):
            return {"ok": False, "code": "INVALID_FEE_RATE", "mode": "BLOCKED", "error": "非法 fee_rate_bps"}
        f_val = _parse_finite_float(fee_rate_bps)
        if f_val is None or not f_val.is_integer() or f_val < 0 or f_val > 10_000:
            return {"ok": False, "code": "INVALID_FEE_RATE", "mode": "BLOCKED", "error": "非法 fee_rate_bps"}
        resolved_fee_bps = int(f_val)

    gate = evaluate_prediction_live_gate(
        ledger_state=ledger_state,
        auto_status=auto_status,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        ledger_path=ledger_path,
        status_path=status_path,
        kill_switch_path=kill_switch_path,
        stake_usd=stk_f,
        post_only=post_only,
        allow_env_key_for_test=allow_env_key_for_test,
    )

    if dry_run:
        try:
            eip = build_clob_eip712_order_typed_data(
                token_id=token_id,
                side=side,
                limit_price=limit_px,
                stake_usd=stk_f,
                maker_address=str(maker_address or ""),
                neg_risk=neg_risk,
                fee_rate_bps=resolved_fee_bps if resolved_fee_bps is not None else 0,
                signature_type=signature_type,
                tick_size=eff_tick,
                allow_zero_address_preview=(maker_address is None),
            )
        except ValueError as err:
            return {"ok": False, "code": "INVALID_ORDER_SPEC", "mode": "BLOCKED", "gate": gate, "error": str(err)}
        return {
            "ok": True,
            "mode": "DRY_RUN_PREVIEW",
            "gate": gate,
            "maker_quote": maker_q,
            "eip712": eip,
            "fee_rate_verified": fee_verified,
            "message": (
                f"已生成 EIP-712 Maker Post-Only 演练单（限价 {maker_q['maker_limit_price']*100:.1f}¢ · "
                f"预计节省滑点 {maker_q['estimated_slippage_saved_bps']:.0f}bps · 费率未核验 · 未向链上广播）"
            ),
        }

    # 6) 非 dry_run：强制经过唯一不可绕过实盘安全闸口
    guard = enforce_prediction_live_order_guard(
        stake_usd=stk_f,
        order_type=order_type,
        post_only=post_only,
        provider="polymarket",
        current_open_exposure_usd=current_open_exposure_usd,
        max_total_open_exposure_usd=max_total_open_exposure_usd,
        ledger_state=ledger_state,
        auto_status=auto_status,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        ledger_path=ledger_path,
        status_path=status_path,
        kill_switch_path=kill_switch_path,
        allow_env_key_for_test=allow_env_key_for_test,
    )
    if not guard.get("ok"):
        # 动态费率请求也被拦截时同时报告资金守卫的原始拒绝原因。
        fee_blocked = resolved_fee_bps is None and clob_client is not None and gate.get("live_unlocked") is True
        return {
            "ok": False,
            "code": "FEE_RATE_UNAVAILABLE" if fee_blocked else str(guard.get("code") or "LIVE_GATE_BLOCKED"),
            "guard_code": guard.get("code"),
            "fee_rate_verified": False,
            "mode": "BLOCKED",
            "gate": guard.get("gate") or gate,
            "maker_quote": maker_q,
            "error": ("费率未核验，" if fee_blocked else "") + str(guard.get("error") or "实盘风控闸口拦截"),
        }

    fetch_fee = getattr(clob_client, "fetch_clob_fee_rate_bps", None)
    actual_fee = fetch_fee(str(token_id or "").strip()) if callable(fetch_fee) else None
    if type(actual_fee) is int and 0 <= actual_fee <= 10_000 and resolved_fee_bps in (None, actual_fee):
        resolved_fee_bps = actual_fee
        fee_verified = True
    if not fee_verified:
        return {
            "ok": False,
            "code": "FEE_RATE_UNAVAILABLE",
            "mode": "BLOCKED",
            "gate": guard.get("gate") or gate,
            "maker_quote": maker_q,
            "error": "实盘签名拦截：无法从 CLOB 获取该 token 的动态 fee_rate_bps，禁止硬编码 0 签名",
        }

    # 7) 全部硬闸门通过后，检查 eth_account 签名库并局部使用私钥（finally 立即清理引用）
    try:
        from eth_account import Account  # type: ignore[import-not-found]
        from eth_account.messages import encode_typed_data  # type: ignore[import-not-found]
    except ImportError:
        return {
            "ok": False,
            "code": "ETH_SIGNER_NOT_INSTALLED",
            "mode": "READY_NEEDS_SIGNER",
            "gate": guard.get("gate") or gate,
            "maker_quote": maker_q,
            "error": "5 重实盘门禁已全部通过，但当前环境未安装 eth-account EIP-712 签名库（可执行 pip install eth-account 启用真实离线签署）",
        }

    pk = ""
    acct: Any = None
    signed: Any = None
    try:
        pk, _, _ = _load_polymarket_private_key_secure(
            secrets_path=secrets_path,
            allow_env_key_for_test=allow_env_key_for_test,
        )
        if not pk:
            return {
                "ok": False,
                "code": "PRIVATE_KEY_UNAVAILABLE",
                "mode": "BLOCKED",
                "gate": guard.get("gate") or gate,
                "maker_quote": maker_q,
                "error": "无法从 PrismVault/本地加密库获取 Polygon 私钥（已禁用明文环境变量静默回退）",
            }
        acct = Account.from_key(pk)
        signer_addr = str(acct.address)
        eff_maker = str(maker_address).strip() if maker_address is not None else signer_addr
        try:
            signed_eip = build_clob_eip712_order_typed_data(
                token_id=token_id,
                side=side,
                limit_price=limit_px,
                stake_usd=stk_f,
                maker_address=eff_maker,
                signer_address=signer_addr,
                neg_risk=neg_risk,
                fee_rate_bps=resolved_fee_bps,
                signature_type=signature_type,
                tick_size=eff_tick,
                allow_zero_address_preview=False,
            )
        except ValueError as err:
            return {
                "ok": False,
                "code": "INVALID_MAKER_ADDRESS",
                "mode": "BLOCKED",
                "gate": guard.get("gate") or gate,
                "maker_quote": maker_q,
                "error": str(err),
            }
        signable = encode_typed_data(full_message=signed_eip["typed_data"])
        signed = Account.sign_message(signable, private_key=pk)
        sig_prefix = str(signed.signature.hex())[:18] + "..."
        return {
            "ok": True,
            "mode": "SIGNED_READY_TO_POST",
            "gate": guard.get("gate") or gate,
            "maker_quote": maker_q,
            "eip712": signed_eip,
            "fee_rate_verified": fee_verified,
            "signer_address": signer_addr,
            "maker_address": signed_eip["typed_data"]["message"]["maker"],
            "signature_type": signature_type,
            "signature_prefix": sig_prefix,
            "message": "已完成 5 重硬门禁校验与本地 EIP-712 离线签名（安全模式未自动链上广播）",
        }
    finally:
        pk = ""
        del pk
        acct = None
        signed = None


__all__ = [
    "DEFAULT_MAX_BOOK_AGE_SEC",
    "DEFAULT_MAX_PRICE_DEVIATION_BPS",
    "DEFAULT_MAX_TOTAL_OPEN_EXPOSURE_USD",
    "HARD_SINGLE_ORDER_CAP_USD",
    "LIVE_REQUIRED_BRIER_SAMPLES",
    "POLYGON_CHAIN_ID",
    "POLYMARKET_CTF_EXCHANGE",
    "POLYMARKET_NEG_RISK_EXCHANGE",
    "SIGNATURE_TYPE_EOA",
    "SIGNATURE_TYPE_GNOSIS_SAFE",
    "SIGNATURE_TYPE_POLY_PROXY",
    "USDC_DECIMALS",
    "VALID_SIGNATURE_TYPES",
    "ZERO_ADDRESS",
    "build_clob_eip712_order_typed_data",
    "compute_maker_post_only_price",
    "compute_paired_skill_significance",
    "enforce_prediction_live_order_guard",
    "evaluate_prediction_live_gate",
    "preview_or_submit_clob_maker_order",
]
