# 5 Typical Quantitative Strategy Failure Modes (Offline 3-Second Demos)

> **Full H1–H35 Archive (All 35 Strategy Scripts, PIT Factors, Configs & 70 Reports — Zero Private Data)**:  
> 👉 [**`Alan-su712/PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive)

---

## Why Only 5 Cases Here + Full 35 in the Archive Repo?

- **Main Repo Stays Lean**: Keeping ~20k LOC of retired historical research scripts out of the main `PrismQuant` repository keeps CI fast, architecture clean, and wheel packages light.
- **100% Verifiable Transparency**: Every single one of the `H1`–`H35` strategy audit scripts, PIT factor modules, and falsification reports is published verbatim (sanitized, zero private data) in [`PrismQuant-H1-H35-Archive`](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive).
- **Instant Offline Reproduction Here**: Run the 5 dominant quantitative failure modes locally in **< 3 seconds** with zero API keys and zero private datasets:

```bash
python examples/falsification_cases/run_5_failure_modes.py
```

## The 5 Featured Failure Modes / 5 大典型死法精选

| # | Reference | Failure Mode / 典型死法 | Lesson for Live Quants / 实战启示 |
| :-: | :--- | :--- | :--- |
| 1 | `H8` | **Turnover & Friction Drag（换手与摩擦吞噬）** | High-churn gross edge turns negative once realistic spread/slippage/fees are deducted. |
| 2 | `H13 / H14` | **Multiple-Testing DSR Collapse（多重检验过拟合）** | Picking the best of 500 noise trials yields fake Sharpe ~1.8 that collapses under Deflated Sharpe Ratio. |
| 3 | `H28` | **Left-Tail Regime Ruin（期权卖方左尾击穿）** | Calm-window carry looks smooth until rare left-tail vol shocks wipe out years of gains. |
| 4 | `H11 / H25` | **Small-Cap Liquidity Illusion（小盘等权流动性幻觉）** | Frictionless equal-weight small-cap alpha evaporates under real ADV market impact. |
| 5 | `H30` | **PIT Anti-Lookahead Collapse（防偷看打回原形）** | Enforcing true Point-in-Time filing dates removes accidental lookahead bias immediately. |
