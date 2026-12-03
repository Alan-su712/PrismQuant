# Changelog / 更新日志

All notable changes to **PrismQuant** are documented in this file.  
本文档记录 **PrismQuant** 的核心版本演进与工程里程碑。

---

## [v0.10.0] — 2026-12-03

### Highlights / 核心发布亮点

#### 1. Scientific Honesty & Anti-Overfitting Research Discipline（科研级反过拟合证伪纪律）
- **35 Pre-Registered Falsification Dossiers (`H1–H35`, `0/35` Passed)**: Every hypothesis evaluated under the same 6-gate stress test (500-trial random-selection p-value, `t+2` execution decay `>= 85%`, 20 bps round-trip slippage) with hard-sealed `<= 2024-12-31` PIT embargo in `research/data_layer/guard.py`.
- **Hardened `PitGate(lag >= 1)`**: Enforced positive lag at both AST compilation (`OPERATOR_REGISTRY["PitGate"].min_values = (1,)`) and NumPy operator execution (`_op_pit_gate`).
- **Delisted Holding Liquidation in Backtesting**: Added strictly causal missing-bar tracking (`>= 5` consecutive missing sessions triggers `DELISTED_LIQUIDATION`) in `alpha_stock_swing_backtest.py` so acquired/delisted tickers never freeze portfolio slots.

#### 2. Exact NumPy/SciPy Mathematical & Microstructure Primitives（轻量科学计算栈精确数学与微结构算子）
- **Vietoris-Rips $H_0/H_1$ Persistent Homology** ($\mathbb{Z}_2$ column reduction), **Order-3 Rough Path Signatures** (Chen's identity `< 1e-16`), **Hermitian Lévy-Area Lead-Lag**, **Debiased Sinkhorn Divergence** ($S_\varepsilon(X,X) = 0$, with pure-NumPy fallback when SciPy is absent), and **Queue-Position-Aware Maker Simulator**.
- **Improved Disjoint-Lag Rough-Volatility Hurst Estimator**: Replaced overlapping 3-bar lags with strictly disjoint lags $\tau \in \{3, 6, 12, 24\}$ plus analytical $\chi_3^2$ measurement-noise floor subtraction ($\frac{1}{2}(\frac{\pi^2}{2}-4)$) and extreme-return overflow clamping, restoring monotonic $H$ discrimination bit-for-bit causally with `compute_rolling_rough_hurst`.
- **Prediction Combinatorial Arbitrage Fix**: Enforced matching `is_barrier_touch` contract semantics in `STRIKE_MONOTONICITY` to eliminate cross-type false arbitrage alerts.

#### 3. PrismVault Local-First Security & Host Defense（本地优先安全与宿主防线）
- **User-Opt-In 4-Factor Sovereign Vault (`SovereignVault`)**: Master password, bilingual security Q&A, offline 160-bit `.pqkey` recovery key, and 100% offline SVG QR TOTP MFA (RFC 6238 verified 6/6).
- **Flexible Hardware-Locked Session Policy**: Supports **Permanent HW-Locked Unseal** (`persist_permanent=True`, survives restarts until manual seal or `KILL`), extended 7d/30d leases, and strictly **Memory-Only Zero-Disk** (`ttl <= 0`) mode, plus one-click policy switching via `POST /api/security/session-policy`.
- **Watermarked Keyed `HMAC-SHA256` Audit Chain**: Paired HMAC-signed watermark anchor detects tail truncation, file clearing/deletion, and unsigned v1 downgrade rewrites.
- **Live TLSv1.2+ / TOFU Certificate Pinning Audit**: `POST /api/security/audit-verify` supports active `check_tls: true` probing against configured exchange endpoints.

#### 4. Alpha-X Derivatives Engine & Local AI Optimization（Alpha-X 衍生品引擎与本地大模型适配）
- **Anti-Chop & Multi-Regime Routing**: Tightened `SQUEEZE_BREAKOUT` efficiency/breakout gates (`KER >= 0.34`, `Z >= 0.55`, OI confirmation), added low-leverage `RANGE_MEAN_REVERSION` for choppy markets, and wired macro/micro chop filtering.
- **Mixed-Domain Slot Quota & Stale Time-Stop**: In `both` mode (`Crypto + TradFi Perps`), caps `TRADFI_PERP` at 1 slot (always preserving `>= 2` slots for 24/7 crypto majors) and auto-releases stale sideways holdings (`TIME_STOP_STALE`).
- **Two-Stage Risk Protection**: `+1.10R` half-risk stop tightening (`-0.45R`) → `+1.65R` profit-locking breakeven (`+0.25R`) → `+2.20R` 40% partial take-profit + ATR chandelier trailing, 3-hour anti-whipsaw stop cooldown, `FuturesRiskGuard` live entry gating, accurate `TAKER_FEE_RATE` accounting, and honest Bybit UTA margin reporting.
- **Local `Qwen3.5:9B` Acceleration**: Full-VRAM GPU inference with Ollama Flash Attention + `q8_0` KV cache, GBNF strict JSON schema locking, and idle VRAM release.

#### 5. Trilingual Local Dashboard & CI Quality Gates（三语零构建看板与 CI 质量门）
- Full `en` / `zh-CN` / `zh-TW` localization across Autopilot Centers, Industrial Quant Core (`L2/L3/L4/L4+`), Prediction Arena, Hypothesis Registry, and Notification Center, with automatic background L4 regime preloading.
- Added `ruff` fatal-error lint, `python -m build` wheel packaging/hygiene verification, and `examples/quickstart_demo.py` automated checks to GitHub Actions CI across Ubuntu & Windows (Python 3.11 / 3.12).
- Verified **625+ Pytest suite passing** with zero hardcoded secrets.
