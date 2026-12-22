# Disclaimer & Legal Risk Disclosure

> **English** | [简体中文](DISCLAIMER_ZH.md) | [Back to README](../README.md)
>
> **Effective for**: PrismQuant `v0.41.0` and all accompanying source code, CLI tools, Web Dashboard, plugins, scripts, and documentation.
> **License**: [Apache License 2.0](../LICENSE)

---

## 1. Open-Source License & "AS IS" Warranty Disclaimer

PrismQuant is released under the **[Apache License, Version 2.0](../LICENSE)**. Consistent with Section 7 and Section 8 of the Apache License 2.0:

- **Provided "AS IS"**: Unless required by applicable law or agreed to in writing, this software, its mathematical modules, execution connectors, research workbenches, and documentation are distributed on an **"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND**, either express or implied—including, without limitation, any warranties or conditions of **TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A PARTICULAR PURPOSE**.
- **Limitation of Liability**: In no event and under no legal theory (whether in tort, contract, negligence, or otherwise) shall the authors, maintainers, or contributors of PrismQuant be liable to any user for direct, indirect, special, incidental, punitive, or consequential damages, including loss of principal, lost profits, forced liquidations, missed executions, tax penalties, data corruption, or business interruption arising out of the use or inability to use this software—even if advised of the possibility of such damages.

### Scope of What Is Open-Sourced vs. Permanently Excluded

PrismQuant draws a strict, permanent line between infrastructure and private trading edges (see [README.md](../README.md) and [CLAIMS.md](CLAIMS.md)):

- **Included in the Public Repository**: The local-first engineering stack, Lumen OS 2.0 research workbench, DuckDB warehouse framework, EDFS (Event-Driven Falsification Scheduler) with process-wide air-gap & Windows AppContainer / POSIX sandbox, 5 Core Built-in Strategies + Custom `.py` 6-gate AST sandbox plugins, generic mathematical skeletons (Pure-Math CTA, GP-2013 / Man AHL 2015 research kernels, Alpha-X, microstructure/RMT/HMM operators), Independent Trading Terminal, `PrismVault` / `SovereignVault`, subprocess plugin sandbox, 13-client STDIO MCP Server, and anti-lookahead verification tooling.
- **Never Distributed in the Public Repository**: Private live **model fingerprints**, personal **training records and weight checkpoints**, proprietary institutional datasets (`data_clean/pre2025/`), or ready-to-profit **live production strategy parameter fingerprints**. No file in this repository should be treated as a turnkey profit-generating trading system.

---

## 2. Not Investment Advice, Brokerage Solicitation, or Profit Guarantee

Nothing in PrismQuant's codebase, Web UI, CLI outputs, AI Agent prompts, LLM risk lights, research reports, or documentation constitutes:

1. **Investment, financial, trading, legal, or tax advice**;
2. **A recommendation or solicitation** to buy, sell, short, hold, or hedge any equity, ETF, option, cryptocurrency, perpetual swap, or prediction-market contract;
3. **Brokerage, dealer, advisory, or custodial services**—PrismQuant is purely local client-side software executed on hardware you control;
4. **Any promise or guarantee of future returns, positive expectancy, capital preservation, or drawdown limits**.

All risk controls and isolation mechanisms built into PrismQuant (including `KILL_SWITCH`, the 6-Layer Hard Risk Control, the global `<= 30x` leverage ceiling, `FuturesRiskGuard`, `SovereignVault`, the custom `.py` 6-gate AST audit, and the EDFS air-gap / AppContainer sandbox) are **best-effort engineering safeguards**, never infallible insurance against financial loss, user misconfiguration, or host OS compromise.

---

## 3. Explicit Disclosure of Four Core Market & Technical Risks

### 3.1 US Equities & Options: Overnight Gaps, Extended-Hours Thin Liquidity & Assignment Risk

- **Price Gaps & Halts**: Equities and ETFs experience overnight gaps, earnings shocks, news-driven limit-up/limit-down (LULD) halts, and sudden spread widening. Stop-loss orders—whether local or broker-side—cannot guarantee execution at or near the trigger price during a gap.
- **Extended-Hours (5x23) Liquidity**: Pre-market, after-hours, and overnight sessions (`us_session_mode = "23h"` / `"extended"`) have materially thinner order books, wider bid-ask spreads, and higher adverse selection than Regular Trading Hours (RTH).
- **Options Specifics**: Options carry rapid time decay (theta), implied-volatility crush, wide multi-leg spreads, early exercise/assignment exposure, pin risk around expiration, and potential total loss of premium paid.

### 3.2 Cryptocurrency Perpetual Futures: Leverage, Funding Rates & Forced Liquidation

- **Amplified Loss via Leverage**: Even conservative leverage magnifies adverse moves; although PrismQuant enforces a global perpetual leverage hard ceiling of `<= 30x` (with mandatory confirmation at `>= 5x`), leveraged positions can still wipe out isolated or cross margin within seconds during extreme volatility.
- **Funding Rate Bleed & Regime Flips**: Perpetual swap funding rates (typically settled every 8 hours) can spike sharply during directional squeezes, eroding carry or reversing expected P&L even when spot direction is correct.
- **Liquidation Engines, Wicks & ADL**: Flash wicks, mark-price vs. index-price divergence, thinning liquidity across exchanges, Auto-Deleveraging (ADL), and exchange margin-mode differences (such as unified trading account margin behavior) can trigger liquidations before client-side or conditional `STOP_MARKET` orders fill cleanly.

### 3.3 On-Chain Prediction Markets (Polymarket & Similar Venues): Oracle Settlement & Smart-Contract Risk

- **Oracle & TWAP Settlement Divergence**: Prediction-market outcomes are settled by external oracles and written resolution rules—not by a single instantaneous CEX ticker print. As empirically documented in PrismQuant's own audit of 24 MB of Polymarket L2 order books and 659 live settlements, **Chainlink 60-second TWAP settlement produced an `8.74%` single-point mispricing rate** relative to instantaneous Binance spot prints before dynamic taker fees and adverse selection.
- **Dynamic Fees & Adverse Selection**: Short-horizon prediction markets impose dynamic fee curves and sharp informed-flow toxicity that can make naive latency or spot-vs-CLOB arbitrage structurally negative expectancy.
- **Smart-Contract, Chain & Governance Risk**: On-chain venues expose capital to Polygon/EVM network congestion, smart-contract bugs, stablecoin (USDC) depeg risk, private-key compromise, and disputed or delayed UMA/oracle resolutions.

### 3.4 Software Defects, Network / API Outages & Simulation-to-Live Reality Gap

- **Software & Configuration Bugs**: Open-source software may contain undiscovered defects in signal logic, state persistence, order serialization, precision rounding, or timezone/session handling.
- **Connectivity, Geo-Blocking & Exchange API Failures**: Local ISP dropouts, proxy/TUN tunnel stalls, DNS failures, exchange HTTP `451` regional blocks, rate-limit throttling (`429`), WebSocket disconnects, Schwab 7-day OAuth refresh expiration, or exchange matching-engine outages can leave positions unmanaged or cause duplicate/rejected orders.
- **Reality Gap**: Backtests and paper simulators cannot perfectly reproduce queue priority, partial fills, latency jitter, market impact, borrow availability, or exchange-side rejection bursts (see [EXECUTION_REALISM.md](EXECUTION_REALISM.md)).

---

## 4. Non-Representativeness of Backtests, OOS, Paper, Shadow & Demo Data

- **Historical & Forward Paper Results**: Historical backtests, walk-forward / out-of-sample (OOS) evaluations, paper trading ledgers (`pquant paper`, `pquant crypto-paper`), and forward shadow-paper runs (`pquant soak`) **are not indicative of future live trading performance**. PrismQuant's own pre-registered H1–H35 scientific falsification ledger records `0/35` passing TradFi strategies across `7,974` trials—a reminder that most seemingly attractive strategies fail under rigorous out-of-sample scrutiny (see [docs/research/STRATEGY_LIBRARY.md](research/STRATEGY_LIBRARY.md)).
- **Synthetic Demo Benchmark (`offline_deterministic_benchmark`)**: Data generated via `pquant data init --demo` or fallback demo modes is **deterministic synthetic data** explicitly tagged `source = "offline_deterministic_benchmark"`. It exists strictly for zero-key UI, pipeline, and mathematical verification. It has zero empirical market validity, and PrismQuant enforces guardrails preventing synthetic demo runs from promoting champion recipes or triggering live trade proposals.

---

## 5. Full Operator Responsibility: Compliance, Taxes, Key Custody & Live Execution

By downloading, modifying, or operating PrismQuant, you acknowledge and agree that **you alone bear 100% responsibility** for:

1. **Regulatory & Legal Compliance**: Determining whether automated trading, margin/perpetual derivatives, options, or prediction markets are lawful in your jurisdiction, and complying with all applicable securities, commodities, derivatives, sanctions, and exchange Terms of Service (including geo-restriction rules).
2. **Tax Reporting & Accounting**: Maintaining complete trade records and fulfilling all capital gains, income, derivatives, and crypto tax reporting obligations in your tax residence.
3. **Self-Custody of Credentials & Keys**: Securing your host operating system, broker/exchange API keys (with **withdrawal permissions strictly disabled**), OAuth tokens, TOTP authenticator secrets, `SovereignVault` master password, and offline 160-bit `.pqkey` recovery file (see [SECURITY.md](../SECURITY.md)).
4. **Live Capital Deployment & Supervision**: Reviewing all parameters, completing extended forward paper soak testing (`pquant soak status` / `pquant go-live check`), actively monitoring open positions, and retaining full responsibility for every live order placed—including any order derived from reviewing an AI Agent proposal in the `Proposal Queue`.

---

## 6. Unsupported Markets Policy: No Chinese A-Shares or Hong Kong Equities

**PrismQuant does not support Chinese A-Shares or Hong Kong equities, has no roadmap or plan to adapt them, and explicitly advises operators NOT to wire A-Share broker adapters independently.**

As detailed in [README.md](../README.md), seven structural and microstructure barriers make independent desktop quantitative trading systematically disadvantaged in those markets:

1. **`T+1` Settlement Lock** (inability to cut broken intraday entries until the next session, forcing unhedged overnight gap exposure);
2. **Daily Price-Limit Liquidity Black Holes** (limit-down queues drive stop-loss fill probability toward `0%`);
3. **Asymmetric & Policy-Constrained Shorting** (scarce, costly retail borrow and sudden policy freezes);
4. **High-Noise, Ultra-Short-Half-Life Momentum** (speculative limit-up chasing and abrupt policy whipsaws);
5. **Small-Capital Structural Disadvantage (`< ¥2,000,000 RMB`)** (adverse selection against co-located institutional quant desks combined with transaction friction and inability to hedge cleanly);
6. **Closed Proprietary Broker Terminals** (high-threshold Windows terminals and strict cancel throttles vs. exchange co-located infrastructure);
7. **Hong Kong Bilateral Stamp Duty, Levies & Board-Lot Friction** (pushing most active/mid-frequency retail expectancy negative before slippage).

PrismQuant focuses exclusively on open-API, `T+0`, two-sided global arenas: **US Equities & Options, 24/7 Crypto Derivatives, and On-Chain Prediction Markets**.

---

## Related Documentation

- [Apache License 2.0 (`LICENSE`)](../LICENSE)
- [Security & PrismVault Architecture (`SECURITY.md`)](../SECURITY.md)
- [Claims & Evidence Ledger (`docs/CLAIMS.md`)](CLAIMS.md)
- [Execution Realism (`docs/EXECUTION_REALISM.md`)](EXECUTION_REALISM.md)
- [Go-Live Runbook (`docs/GO_LIVE_RUNBOOK.md`)](GO_LIVE_RUNBOOK.md)
- [Live Trading Manual (`docs/LIVE_TRADING_MANUAL_EN.md`)](LIVE_TRADING_MANUAL_EN.md)
