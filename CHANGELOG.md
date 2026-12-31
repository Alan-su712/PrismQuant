# Changelog / 更新日志

All notable changes to **PrismQuant** are documented in this file.  
本文档记录 **PrismQuant** 的核心版本演进与工程里程碑。

---

## [v0.42.0] — 2026-12-31 · Lumen OS 2.0 | 三市场研究台、模拟盘止损与交易确认修复、Windows 桌面升级 | Research Labs, Paper Execution & Desktop

**这次升级解决三个日常问题。** 看盘时，能否确认行情来自选定的市场？模拟盘没有动作时，能否分清是策略没发信号、行情缺失，还是引擎在等模型？复盘时，能否核对一笔收益使用了哪天的数据、按什么价格成交？

**升级前请读**　Windows 提供安装版和便携版。请先退出旧客户端，备份本机配置与模拟账本。研究报告需要在本机单独提供。升级不会根据研究结果开启实盘交易。

> **Windows 预览版已知问题**　GitHub 的 Windows 发布环境中，窗口宽度设为 1500 时，内容区宽度和文字侧栏展开两项检查未通过。本机两次复验均通过。发布页的安装包与便携包由本机构建。云端差异仍待定位。
>
> **Windows Preview**　Two layout checks failed on the hosted Windows release runner at a requested width of 1500. They cover content width and expanded navigation. Both passed on two local runs. The installer and portable ZIP were built locally. The discrepancy remains open.

### 版本对照与验收 / Release telemetry

| 范围 / Scope | v0.41.0 → v0.42.0 |
|---|---|
| 标签差异 / Tagged changes | 609 个文件有变化，新增 101,471 行，删除 30,858 行。统计包括文档、测试和资源。 |
| 桌面与看板 / Clients | Windows 桌面目录 165 个文件，网页看板 28 个文件，命令行模块 3 个文件有变化。 |
| 研究内核 / Research OS | 29 个文件有变化。新增 `availability.py`、`earned_evolution.py`、`lab_reports.py`、`opra_defense.py`。 |
| 回归测试 / Regression | 测试目录 243 个文件有变化。发布任务中的 Python 测试 **7,478 通过，6 跳过**。 |
| 桌面实测 / Desktop | 本机离线功能 **841/841**，视觉 **2,498/2,498**。云端 Windows 另有上述两项失败。 |
| 持续集成 / CI | Ubuntu Python 3.11、3.12 与 Windows Python 3.11 通过。Windows Python 3.12 在桌面终端检查阶段失败。 |

以上为两个版本标签的文件差异和本版各自的测试结果。文件数不代表新增功能数。不同测试集存在交叉，不合计为总用例数。

### 中文更新详情

#### 1. 美股模拟盘 · 止损不再等模型，股票池缺价有迹可查

- **修复本地模型拖慢止损检查。** 以前生成风险灯时，模型迟迟不返回，下一轮止损检查也会跟着等。现在模拟盘可以先检查风险。模型结果必须在本轮决策前收到，且仍属于同一套筛选规则，才可以使用。
- **修复缺报价时股票池看起来像没启动。** 无有效价格时保留逐只标的的缺价说明。没有价格的股票不会据此生成模拟委托。排查时可以先看哪些股票缺行情，再判断策略是否真的没有信号。
- **修复账户状态混淆。** 选择美股账户时，不再把其他渠道的账本当成本账户。缺少账户快照时显示未知。只有只读风险快照可用时，可以查看风险，但不能据此宣称模拟引擎正在运行。
- **修复回测时点错位。** 交易信号、下一次可成交时间和实际持有期分开计算。停牌、报价空档或样本结束时没有可执行价格，就保留未成交状态。信号出现前已经发生的涨幅不能记到新仓上。

#### 2. 嘉信 OPRA 期权链 · 防止把残缺采集当成完整交易日

- **大请求按到期日拆分。** 对 SPY、QQQ 等合约数量多的标的，完整请求遇到容量限制时，按到期日拆分再合并。认证或其他请求错误不会被当成容量问题反复拆分。
- **检查最后一页和最后收件时间。** 缺到期日、重复远期页或只取到部分链时，不计作完整样本。整批数据最早只能从最后一页收到之后使用，不能把整条链回填到第一页的时间。
- **修复收盘附近的调度。** 补历史数据后重新读取时间，等待期间跨过收盘点也会重新判断。优先补必需的标的日线，不能仅凭库里有足够多行就认定日期完整。
- **修复失败计数。** 全部请求失败不能显示为采集成功。数据库暂时被占用时先保留采集原件，便于重试。归档读取失败也不能直接认定旧报价已经被新报价替代。

#### 3. Alpha-X 加密模拟 · 盘口在动，止损价格也要单独检查

- **修复币安永续行情订阅。** 盘口持续刷新时，止损依赖的标记价仍可能没有更新。现在分别检查两条数据流，连接过程中新增的标的也要完成订阅。不能拿盘口消息数量当作标记价正常的证明。
- **修复自动杠杆被固定设置覆盖。** 模拟盘分别核对下单金额、杠杆模式和可用风险额度。已有固定倍数的委托不会因为用户后来切到自动档而自行升档。不同标的共用风险预算，余额太小时不生成无法成交的小单。
- **修复资金费率显示。** 核对交易所、合约类型、费率和计费周期。来源降级时不把其他交易所的数据标成当前渠道。缺少周期时不再统一标成八小时，缺少费率也不显示成零。
- **区分现货与永续。** 同名交易对的行情、图表和账户价值分开读取。现货成本未知时不把当前市值填成成本，也不据此显示盈亏为零。

#### 4. 预测市场 · 预演、成交和结算分别核对

- **修复合约找不到时预演了另一场市场。** 指定市场不存在时停止预演。刷新盘口时同时核对市场和买入方向，避免把肯定方向的报价套给否定方向。
- **修复概率为零时被替换成 50%。** 明确的零值继续保留。缺失的概率、没有成交和已经结算但收益为零，会分别记录。
- **修复旧确认可能平掉新仓。** 在确认窗口打开期间，如果原仓已经平掉并重新开仓，提交时核对开仓时间、方向、合约和份额。条件不符则拒绝旧请求。
- **新增独立模拟盘只读页签。** 可查看第三套模拟状态，原有两套账本保持独立。公开安装包不附带模型、历史账本或常驻采集任务。没有本机状态文件时不会编造交易。

#### 5. Lumen OS 2.0 · AlphaForge、EDFS 与跨代进化

- **EDFS 事件调度。** 数据条数足够，但最后一根行情仍是旧的，或者当前这根还没结束，都不能算作新一轮研究。检查没有获得新数据时，不推进研究进度，也不覆盖上一份有效报告。
- **AlphaForge（CADS）跨代对照。** 只有实际完成、次序正确且没有重复的记录才能计入贡献。父代和子代给出相同排名时，不因为换了一代就调整资金。未完成轮次不能拿来增加有效试验数。
- **修复因子方向展示。** 同时保留原始高低组收益差和事后选向结果。原始差额为负时，界面可以直接看到负号。全样本表现再好也不能替代最近一段时间的证据。
- **修复研究指标串用。** 样本内、样本外和全期指标分别读取。夏普比率为零时不再借用另一段数据。CTA 回测回传实际调仓间隔，图表抽样时保留最后一根行情。
- **影子模拟与竞技场。** 操作前核对部署编号和状态版本。确认期间部署被替换时，旧操作不能推进新部署。价格、时间或来源证据不完整时，不推进对照结果。
- **防止事后数据影响历史判断。** 回归用例覆盖延迟到达的行情、后续上市的股票、未来价格变动和停牌。检查重点是改动未来数据后，早先的选股和成交记录是否仍保持一致。

#### 6. 桌面、网页和命令行 · 三端查看同一份研究报告

- 在桌面或网页打开 **研究台 → 实验室**，选择美股、加密市场或预测市场，再选两组情景。可以逐项比较收益、费用和回撤。任一侧缺数据时，差额保留为空。
- 本机报告要通过分组、摘要和内容检查。报告缺失或校验失败时显示不可用。开启隐匿后清除已展示的研究内容。
- 命令行增加 `lab` 查询。下面第一条列出本机报告，第二条打开美股第一项研究的第一个情景。将 `us` 换成 `crypto` 或 `prediction` 可切换市场。

```sh
pquant console -c "lab"
pquant console -c "lab us 1 1"
```

#### 7. Windows 桌面 · 终端、导航、登录与设置

- **市场终端。** 在美股与期权、加密订单流、多周期联动和板块热力之间切换。修复高缩放下分组标题截字、四档盘口显示不全、短窗口报价区被挤没，以及期权链出现滚动条后末列表头被遮挡。
- **行情联动。** 切换代码、周期或渠道后，迟到的旧响应不能覆盖新图。自选列表使用批量报价。盘口标明来源和单位，行情不足时不把参考报价当成可交易的实时深度。
- **首次启动与登录。** 选择密码保护时，后端未就绪或写入失败不能把设置标成完成。移除登录页没有生效的动态口令输入，金库验证仍单独处理。
- **隐私与会话。** 登录前不恢复上一个账户的首页。锁屏、退出或切换服务地址后，旧请求不能把账户响应写入新会话。账户、持仓与研究明细一并响应隐匿操作。
- **工作台。** 更新导航、全局搜索、创意工坊、设置、关于页和更新日志阅读器。修复界面动效开关方向与实际效果相反的问题。首次进入总览时跟随已配置的渠道。

#### 8. 委托、实盘授权与风险对账

- **修复确认的是一笔，发出去的是另一笔。** 弹窗打开时记录标的、方向、金额、单型和价格。确认期间改动关键字段会让旧确认失效。按钮和快捷键共用防重复提交检查，回执按原委托显示。
- **实盘逐笔确认。** 旧版保存的免确认偏好不能跳过实盘手工确认。提交前复核账户、报价来源、时效和权限。遇到已经进入对账的请求，不把它显示成新成交。
- **区分自动执行授权和进程状态。** 开启授权不证明守护进程已启动。核对渠道、执行模式、配置版本和心跳后再展示运行状态。另一窗口已切换策略或账户时，旧确认不能覆盖新配置。
- **修复单边数据被标为已对账。** 两边都为空，或只有一个来源，不能算匹配。模拟与实盘持有同一标的时，分别列出来源。急停界面也不再把已发出降级请求写成全部撤单成功。

### English highlights

#### 1. US equities and OPRA collection

- Local model inference no longer blocks the paper stop check. A result must arrive before the decision and still belong to the active filter. Missing marks produce per-symbol diagnostics without generating orders.
- Paper and live snapshots retain separate ownership. A read-only risk snapshot does not establish that a paper engine is running. A missing account no longer implies a fresh starting balance.
- Oversized Schwab option-chain responses can be fetched by expiration. The collector checks completeness and duplicate pages. The combined chain becomes available only after the final receipt.
- Collection rechecks the clock after backfills, prioritizes required daily prices and preserves raw receipts when the warehouse is locked. An all-failed request batch cannot count as a successful close.

#### 2. Alpha-X and prediction markets

- Binance futures depth and stop-reference marks have separate subscription checks. A busy order book cannot establish that mark prices are current.
- Paper sizing now distinguishes leverage mode, notional and remaining risk capacity. A pending fixed-leverage ticket cannot silently upgrade when the profile changes. Spot and perpetual balances remain separate.
- Funding views retain the actual source and settlement interval. Unknown costs, rates and intervals stay unknown.
- Prediction previews reject unknown market IDs. Book refreshes bind the market and side. A zero probability remains zero. Early exits check that the position confirmed by the user still exists unchanged.
- A third paper monitor can display independent local state. The Windows download does not install a private model, account history or a background collector.

#### 3. Lumen OS 2.0 and research integrity

- EDFS checks for new, completed observations before advancing a research cycle. A scheduled check without eligible data leaves the previous report intact.
- AlphaForge generation accounting rejects incomplete, duplicated and out-of-order receipts. Identical parent and child rankings do not trigger a capital shift.
- Raw quantile spreads retain their sign alongside retrospective direction selection. A zero Sharpe ratio stays in its own evaluation period. CTA results report the applied rebalance interval and sampled charts retain the final bar.
- Shadow operations check deployment identity and revision. Historical regression cases change later prices and listing dates to check that earlier decisions remain unchanged. These tests do not establish profitability.

#### 4. Desktop, dashboard and command line

- The three clients expose the same locally supplied lab reports. Compare two scenarios by return, fees and drawdown. Missing inputs produce an unavailable difference. The CLI commands above work from the installed console.
- The Windows terminal includes equity options, crypto order flow, linked time frames and sector heatmaps. Fixes cover clipped headers, the last options column, short windows and stale quote responses after symbol changes.
- First-run password setup requires a successful backend response. Session changes invalidate late cache writes. Signing in no longer restores another account’s home view.
- Manual order confirmation captures the original request. Edits invalidate confirmation, repeated clicks share a submission guard and live orders require explicit confirmation. Automation permission and daemon activity are reported separately.
- Reconciliation distinguishes single-source evidence from a verified match. A missing counterpart or two empty snapshots cannot establish agreement.

### 下载与公开范围 / Downloads and disclosure

- [Windows x64 安装程序 / Installer](https://github.com/Alan-su712/PrismQuant/releases/download/v0.42.0/PrismQuant-Setup-v0.42.0-Preview-win-x64.exe) · [Windows x64 便携包 / Portable ZIP](https://github.com/Alan-su712/PrismQuant/releases/download/v0.42.0/PrismQuant-Windows-x64-Preview.zip)
- [完整代码差异 / Full comparison](https://github.com/Alan-su712/PrismQuant/compare/v0.41.0...v0.42.0) · [中文使用指南](https://github.com/Alan-su712/PrismQuant/blob/v0.42.0/docs/QUICK_START_ZH.md) · [Quick start](https://github.com/Alan-su712/PrismQuant/blob/v0.42.0/docs/QUICK_START.md)
- 公开版保留证伪账本与公开研究证据。私人模型和策略指纹、训练记录、未公开实验、凭据与个人账本不随包分发。回测及模拟成交不构成收益承诺。
- Public evidence remains available. Private fingerprints, training records, unpublished experiments, credentials and personal ledgers are excluded. This release does not enable live trading automatically.

---

## [v0.41.0] — 2026-12-22 · `[AlphaForge (CADS) Autonomous Research Core, Deribit Barrier Pricing Hardening, Zero-Trust P0 Audit Cleanup, Research Integrity Audits & Embedded Windows 11 All-in-One Workstation · AlphaForge (CADS) 自主科研内核 × Deribit 障碍期权定价物理纠偏 × 零信任 P0 审计大清零 × 因子增量与跨代进化严谨审计 × Windows 11 内嵌引擎一体机]` · **Lumen OS 2.0**

> [!NOTE]
> **Release `v0.41.0` / 版本更新**：本次版本聚焦「科研可信度 + 实盘与预测风控硬门 + 原生桌面一体机体验」。新增严格因果 2D 面板因子代数、四维法医尸检与确定性修复、Purged WF / CPCV PBO / DSR+HLZ 多重检验门禁、逐折重训与因子增量审核（负贡献因子自动淘汰并允许退回纯基线）；完成 Deribit 障碍期权偏斜去偏、1m 离散监控与近端插针护栏，以及覆盖实盘/纸盘/预测/安全/桌面契约的 40 项零信任 P0/P1 回归修复；Windows 11 原生桌面端升级为内嵌独立 Python 3.12.8 引擎的一体机安装包与便携包。同时完成自主因子消融与跨代进化真实历史对照实验（两项主假设均如实拒绝，未修改门槛、未动用 2025 年后封存数据）。

### Release Telemetry / 版本工程体量总览 (v0.40.0 → v0.41.0)
| Track / 维度 | Quantitative Footprint / 工程统计 |
|---|---|
| **Research OS / AlphaForge (`quant_system/research_os/`)** | **4** new research modules (`panel_alpha_algebra`, `autopsy_synthesizer`, `purged_validation`, `nested_validation`) + **2** new experiment scripts; **234** governed Python modules · **793** module-level edges · **0** contract violations |
| **Windows 11 Native Desktop (`desktop-win/`)** | **14** new desktop source files (tiling workspace, Dawn/LeiBox motion controls, engine dock, market terminal, live positions, quant engine, AlphaForge rigor panel, first-run setup, frosted glass capture, external font collection, workspace link broker, UI activity gate) + **7** per-locale JSON packs + embedded Python 3.12.8 engine bundler |
| **Automated Verification (`tests/quant_system/`)** | **8** new test suites: 40-case zero-trust P0/P1 regression, AlphaForge scientific rigor (21 cases), Deribit barrier skew/wick guard, embedded runtime, rigor arena API, singleton/memory guard, generation value and nested factor validation; **1,379** collected tests |
| **Companion Engine & Governance** | `rust/prismquant-engine/` (Tokio + Axum + rustls hot-path HTTP/SSE & Binance WS companion) + `.github/CODEOWNERS` + 「二留、二冻、三砍」product focus charter + `scripts/daily_maint.{ps1,vbs}` |

---

### English Highlights (v0.41.0)

#### 1. AlphaForge (CADS) & Research OS Scientific Integrity (`quant_system/research_os/`)
- **Strictly Causal 2D Panel Factor Algebra (`panel_alpha_algebra.py`, `factor_lab.py`, `asymmetric_scheduler.py`)**:
  - Added `PanelFeatureBundle` / `build_aligned_feature_panel` with causal timestamp-union alignment (no backward fill), explicit separation of `listed_mask` and `tradable_mask`, masked cross-sectional operators (`cs_rank_masked`, `cs_zscore_masked`, `cs_demean_masked`, `cs_winsorize_masked`, `cs_neutralize_masked`), strictly causal cross-modal features (`mkt_ret`, `resid_ret_20`, `amihud_shock`) and market-gated crypto derivative features (`funding_pressure`, `funding_carry_ir`, `oi_change_z`, `oi_price_div`).
  - Added time-lagged pooled ridge orthogonal residual gate with HAC t-statistics, 2D-aware factor evaluation (`compile_and_eval_panel_factor`), and `verify_formula_prefix_invariance` to prove future perturbations cannot alter historical factor outputs.
- **Factor Autopsy & Deterministic Repair (`autopsy_synthesizer.py`)**:
  - Added canonical AST topology hashing with window buckets, a serializable `AutopsyGraveyard` for zero-cost rejection of isomorphic noise clones, in-sample-only four-cause diagnosis (`FRICTION_KILLED` / `REGIME_INVERTED` / `TAIL_CROWDED` / `TRUE_NULL_NOISE`), and GP-2013 closed-form tau derivation from AR(1) decay and fee kappa (no grid search).
- **Anti-Overfit Scientific Gates (`purged_validation.py`, `ai_central_dispatcher.py`, `shadow_paper_bridge.py`)**:
  - Added causal volatility-target returns, anti-degeneracy checks, fail-closed legacy champion audit, strictly non-overlapping Purged & Embargoed walk-forward with 2x slippage stress, CPCV/PBO with real benchmark enforcement (`M >= 4`), DSR + Harvey-Liu-Zhu multiple-testing gate, Diebold-Mariano paired HAC test, Ledoit-Wolf HAC Sharpe-difference test, and 3-slot parallel shadow arena with persisted drawdown and duplicate-bar rejection.
- **Factor Incremental Value, Negative-Contribution Pruning & Cross-Generation Validation (`nested_validation.py`, `scripts/run_factor_ablation.py`, `scripts/run_generation_value.py`)**:
  - Added true per-fold retraining with isolated training prefixes and inner incremental audit over single factors, full blend and leave-one-out combinations; factors must pass net return, 2x-slippage return, drawdown, Sharpe and multiple-testing-significance checks, with recipe-count correction applied in production; remaining factor weights are never inflated and failing factors fall back to the pure baseline.
  - Real historical A/B experiments are published in `research/alpha_ablation_20261222.{md,json}` and `research/generation_value_20261222.{md,json}`: enabling autonomous factor fusion degraded 10-year cumulative net return from 16.57% to 4.48% (95% CI of annualized daily net return difference [-2.150, -0.164] pp), and fourth-generation memory did not pass the pre-registered primary comparison (4/5 fold wins but CI [-0.282, +1.365] pp crossed zero and equal-budget first generation outperformed 17.07% vs 16.00%). All 8 candidate factors were rejected during training-tail audit and both arms fell back to baseline. 2025+ sealed data was not touched.
- **Research Ledger / Honesty Discipline**: Added experiment registry sections, runner instructions, machine-readable results and updated `research/trials.csv` / `research/trial_counter.txt`; negative results remain public and are not promoted to production.

#### 2. Prediction Market, Deribit Barrier Pricing & Zero-Trust P0 Hardening (`quant_system/prediction/`, `quant_system/broker/`, `quant_system/risk/`, `quant_system/security/`, `quant_system/venues/`)
- **Deribit Barrier Pricing Physics Corrections (`deribit_options_pricer.py`)**: Fixed `1m` discrete monitoring for one-touch barriers, added skew-jump diffusion de-biasing for touch-down NO contracts (preserving raw wing tail risk for BET_NO), added near-touch wick guard with dynamic `0.75 * daily_sigma_pct` distance and effective min-edge checks, and kept euro digital Breeden-Litzenberger pricing tier separation.
- **CLOB / Dual WS / V2 Ledger Integrity**: Fail-closed on one-sided CLOB gamma/synthetic fallbacks, reject crossed books, clear stale books on dual-WS desync/ghost books, harden v2 prediction ledger re-entry and `VOID_50_50` settlement.
- **40-Case Zero-Trust Audit Regression Suite (`test_zero_trust_audit_p0_regressions.py`)**: Fixed live broker unresolved-order handling and OKX client order IDs; paper broker lock/concurrency and low-price precision; `OrderVelocityBreaker` preserving protective SELL/exits; futures risk liquidation precision and NaN handling; Binance perp naked-position rollback and conditional stop placement; OKX/Gate/KuCoin contract-unit confusion; dynamic trailing-stop order sequencing; pure-math CTA live routing; `ws_stream` poll fix; shadow arena drawdown persistence and same-bar rejection; real fill slippage / no silent broker rejection; downsampled turnover conservation; blind validation parameter preservation and fail-closed behavior; dispatcher worker exception convergence to failed; step-route external override rejection.
- **Security & Isolation**: Blocked left-track 90-day freeze override bypass; banned I/O and pickle in custom strategy AST sandbox; enforced vault TOTP/recovery-key authentication before factory reset; hardened `init_supervisor` PID command-line verification; fixed options-chain path traversal; aligned backend/desktop contracts and packaging/CI workflow contracts.

#### 3. Windows 11 Native Desktop Upgrade & All-in-One Packaging (`desktop-win/`)
- **New Native Workspace Capabilities**: Added `TilingWorkspaceHost` multi-window tiling/link groups with `WorkspaceLinkBroker`, `DawnUiMotionControls` / `LeiBoxMotionControls` GPU motion controls, `EngineDockDrawer`, `MarketTerminalView`, `LivePositionsView`, `QuantEngineView`, `Research/AlphaForgeRigorPanel`, `FirstRunSetupWindow`, `FrostedGlassCapture`, `UiActivityGate`, and lazy `ExternalFontCollection` to reduce embedded font payload.
- **Localization & Visual Polish**: Added 7 per-locale JSON packs (`de-DE`, `en-US`, `es-ES`, `fr-FR`, `ja-JP`, `ko-KR`, `zh-TW`) for complete eight-language coverage; refined table outer corners, header separators, login dialog baseline and hover states; added Moomoo venue logo asset. Rebuilt the eight-language runtime layer: Avalonia text-property hooks now translate data-driven updates in real time, source tracking survives repeated refresh and language switching, longest-match segmentation handles interpolated Chinese strings with English fallback, and 331 core labels received supplementary ja/ko/de/fr/es translations; fixed the locale-pack builder so ExactDict/ExtraExact entries are no longer dropped, and synchronized every web/desktop version string to v0.41.0.
- **True All-in-One Distribution**: Added `bundle_embedded_engine.ps1` to embed standalone Python 3.12.8 into the self-contained Windows build, portable `.portable` marker with `PRISMQUANT_RUNTIME_DIR` / `PRISMQUANT_SECRETS_DIR` isolation, and updated both release workflows to ship the installer `.exe` and portable ZIP with the embedded Python engine.

#### 4. Platform Operations, Resource Guards & Repository Governance
- **Runtime Guards**: Added OS-level single-instance locks (`SingleInstanceLock`, Windows named mutex with file-lock fallback), default BLAS/OpenMP thread caps (`2`), bounded LRU dashboard caches, Autopilot max-worker cap (`<= 3`), heavy-job RSS watermark guard with `gc.collect()`, and graceful exit paths.
- **Companion Rust Engine**: Added `rust/prismquant-engine/` (Tokio/Axum/rustls HTTP/SSE gateway + Binance WebSocket core, Windows Job Objects integration; build `target/` ignored).
- **Governance & Release Hygiene**: Added `.github/CODEOWNERS`, updated `CONTRIBUTING.md` with the 「二留、二冻、三砍」 product focus charter, added `scripts/daily_maint.{ps1,vbs}`, ignored local private plugin/agent/temp files, and synchronized version anchors to `0.41.0` across Python packages, CLI, dashboard, desktop and installer.

---

### 中文核心更新亮点 (v0.41.0)

#### 1. AlphaForge (CADS) 与 Research OS 科研严谨性（`quant_system/research_os/`）
- **严格因果 2D 面板因子代数（`panel_alpha_algebra.py`、`factor_lab.py`、`asymmetric_scheduler.py`）**：
  - 新增 `PanelFeatureBundle` / `build_aligned_feature_panel`，按时间戳并集严格因果对齐（禁止后向填充），区分 `listed_mask` 与 `tradable_mask`；新增掩码横截面算子（`cs_rank_masked`、`cs_zscore_masked`、`cs_demean_masked`、`cs_winsorize_masked`、`cs_neutralize_masked`）、严格因果跨模态特征（`mkt_ret`、`resid_ret_20`、`amihud_shock`）及按市场域硬锁的加密衍生品特征（`funding_pressure`、`funding_carry_ir`、`oi_change_z`、`oi_price_div`）。
  - 新增严格滞后的池化岭回归正交残差门与 HAC t 统计量、2D 因子求值（`compile_and_eval_panel_factor`）及 `verify_formula_prefix_invariance` 前缀不变性验证，证明篡改未来数据不会改写历史因子输出。
- **因子法医尸检与确定性修复（`autopsy_synthesizer.py`）**：
  - 新增基于 Python AST 的规范化拓扑指纹（常量分窗归桶）、可序列化 `AutopsyGraveyard` 零算力拦截同构噪声克隆、仅样本内四维死因诊断（`FRICTION_KILLED` / `REGIME_INVERTED` / `TAIL_CROWDED` / `TRUE_NULL_NOISE`），以及基于 AR(1) 衰减与费率 κ 的 GP-2013 闭式 tau 推导（不做网格挑优）。
- **反过拟合科学硬门禁（`purged_validation.py`、`ai_central_dispatcher.py`、`shadow_paper_bridge.py`）**：
  - 新增严格因果波动率目标化、反退化检查、旧冠军 Fail-Closed 审计、严格不重叠 Purged & Embargoed 滚动验证与 2 倍滑点压测、强制 `M >= 4` 真实基准的 CPCV/PBO、DSR + Harvey-Liu-Zhu 多重检验门禁、Diebold-Mariano 配对 HAC 检验、Ledoit-Wolf HAC 夏普差检验，以及 3 槽位平行影子竞技场（持久化回撤、拒绝同时间戳重复推进）。
- **因子增量价值、负贡献淘汰与跨代进化验证（`nested_validation.py`、`scripts/run_factor_ablation.py`、`scripts/run_generation_value.py`）**：
  - 新增真正的逐折重训流程（隔离训练前缀、不窥探最终留出区间）与训练尾段增量审核：比较单因子、完整组合、逐个移除效果，因子须同时通过净收益、双倍滑点收益、最大回撤、夏普及按比较次数校正的显著性检验；生产调度器将同轮参与筛选的配方数量计入校正；被淘汰因子不放大剩余因子权重，全部失败时退回纯基线。
  - 真实历史对照实验完整公开于 `research/alpha_ablation_20261222.{md,json}` 与 `research/generation_value_20261222.{md,json}`：开启自主因子融合使十年累计净收益从 16.57% 降至 4.48%（年化日均净收益差 95% 区间 [-2.150, -0.164] 个百分点）；跨代对照第四代五折赢四折（16.00% 对 10.24%），但收益差 95% 区间 [-0.282, +1.365] 个百分点跨零且等实耗第一代以 17.07% 反超，主假设被拒绝。8 个候选因子均在训练审核中被剔除，两组最终退回纯基线。未读取 2025 年后封存数据。
- **研究账本与诚实科研纪律**：实验预登记、运行记录、机器可读结果与 `research/trials.csv` / `research/trial_counter.txt` 同步更新；负面结果公开保留，不将其晋级为生产策略。

#### 2. 预测市场、Deribit 障碍定价与零信任 P0 加固（`quant_system/prediction/`、`broker/`、`risk/`、`security/`、`venues/`）
- **Deribit 障碍期权定价物理纠偏（`deribit_options_pricer.py`）**：修正一触式障碍 `1m` 离散监控，为向下触碰 NO 合约加入偏度跳跃扩散去偏（BET_NO 保留原始翼部尾部风险），加入近端插针护栏（动态 `0.75 * daily_sigma_pct` 距离与有效最小 Edge 校验），并保留欧式数字期权 Breeden-Litzenberger 分级定价。
- **CLOB / 双 WS / V2 账本完整性**：单边 CLOB 盘口 Fail-Closed，拒绝倒挂盘口，双 WS 失步/幽灵盘口时清盘重连，加固 v2 预测账本重入与 `VOID_50_50` 结算。
- **40 项零信任审计回归套件（`test_zero_trust_audit_p0_regressions.py`）**：修复实盘未解析委托与 OKX 客户单号；纸盘并发锁与低价精度；`OrderVelocityBreaker` 保留保护性卖出/退出单；期货强平精度与 NaN；币安永续裸仓回滚与条件止损下单；OKX/Gate/KuCoin 合约张/币乘数混淆；动态移动止损先挂新再撤旧；纯数学 CTA 实盘路由；`ws_stream` 轮询异常；影子盘/竞技场回撤持久化与重复 bar 拦截；真实成交滑点与禁止静默拒单；降采样换手守恒；盲测参数保持与 Fail-Closed；调度器 worker 异常收敛为 failed；HTTP 计步路由拒绝外部覆盖。
- **安全与隔离**：关闭 90 天左轨冻结自授权后门；自定义策略 AST 沙箱封禁文件 I/O 与 pickle；恢复出厂设置强制金库 TOTP/恢复密钥校验；`init_supervisor` 校验 PID 命令行防误杀；期权链接口拦截路径穿越；对齐后端与桌面端契约及打包/CI 契约。

#### 3. Windows 11 原生桌面端升级与一体机打包（`desktop-win/`）
- **原生工作台能力**：新增 `TilingWorkspaceHost` 多窗口平铺/联动组（`WorkspaceLinkBroker`）、`DawnUiMotionControls` / `LeiBoxMotionControls` GPU 动效控件、`EngineDockDrawer`、`MarketTerminalView`、`LivePositionsView`、`QuantEngineView`、`Research/AlphaForgeRigorPanel`、`FirstRunSetupWindow`、`FrostedGlassCapture`、`UiActivityGate`，以及按需懒加载的 `ExternalFontCollection` 降低内嵌字体体积。
- **多语言与视觉细节**：新增 7 份分语种 JSON 资源（`de-DE`、`en-US`、`es-ES`、`fr-FR`、`ja-JP`、`ko-KR`、`zh-TW`），补齐八国语言；优化表格外轮廓圆角与表头分割线、登录框底线与按钮悬停状态；新增 Moomoo 官方图标资源。 重构八国语言运行时：通过 Avalonia 文本属性钩子实时翻译数据刷新写入的新文案，修复反复刷新与切语言时源文案串词/回退中文的问题，新增最长匹配分段翻译兜底（动态拼接中文串按词条翻译、缺词回退英文而非泄漏中文），并补充 331 条核心界面词条的日/韩/德/法/西人工译文；修复资源包构建器导致 ExactDict/ExtraExact 词条被丢弃的解析缺陷，同时把 Web 看板与桌面端全部版本号统一同步为 `v0.41.0`。
- **真正一体机分发**：新增 `bundle_embedded_engine.ps1` 将独立 Python 3.12.8 内嵌进自包含 Windows 构建；便携包写入 `.portable` 标记并隔离 `PRISMQUANT_RUNTIME_DIR` / `PRISMQUANT_SECRETS_DIR`；两条发布流水线同步打包带内嵌 Python 引擎的 `.exe` 安装包与便携 ZIP。

#### 4. 平台运维、资源守卫与仓库治理
- **运行时守卫**：新增 OS 级单实例锁（`SingleInstanceLock`，Windows 命名互斥量 + 文件锁回退）、默认 BLAS/OpenMP 线程上限（`2`）、Dashboard 有界 LRU 缓存、Autopilot 工作线程上限（`<= 3`）、重型任务 RSS 内存水位守卫与 `gc.collect()`、优雅退出路径。
- **Rust 伴生引擎**：新增 `rust/prismquant-engine/`（Tokio/Axum/rustls HTTP/SSE 网关与 Binance WebSocket 核心、Windows Job Objects 集成；`target/` 已忽略）。
- **治理与发布卫生**：新增 `.github/CODEOWNERS`，在 `CONTRIBUTING.md` 写入「二留、二冻、三砍」产品聚焦宪章，新增 `scripts/daily_maint.{ps1,vbs}`，忽略本地私有插件/Agent 元数据/临时文件，并将 Python 包、CLI、看板、桌面端与安装包版本号统一同步至 `0.41.0`。

---

## [v0.40.0] — 2026-12-19 · `[PrismQuant Desktop for Windows 11 Public Preview (.NET 10 + Avalonia 11 + Skia 120fps Acrylic · Lumen OS 2.0), Institutional Desktop Backend APIs, Prediction Market Phase 9 Full-Stack Rebuild & Dual-Track Execution Parity · PrismQuant Windows 11 原生桌面端公开预览版（Lumen OS 2.0）× 机构级风控对账与副驾驶中台 × 预测市场 Phase 9 全栈机构级重构 × 双域执行层同源槽位对齐]` · **Lumen OS 2.0**

> [!NOTE]
> **Major Milestone Release (`v0.40.0`) + Windows 11 Native Desktop Public Preview (`v0.40.0 Preview`, `71` source files / `31,991` LOC / `17` embedded assets, Zero Web-Shell) + Institutional Risk/Reconcile/Options/Copilot Backend APIs + Prediction Market Phase 9 Full-Stack Rebuild (`+4,000+` LOC across 13 engines) + Shadow-to-Live Human Approval Loop & Execution-Layer Slot Parity (`37` core files `+5,411/-1,457` LOC, `6` new test suites / `43` new test cases) / 跨时代大版本里程碑（`v0.40.0`）× Windows 11 原生桌面端公开预览版（`v0.40.0 Preview`，71 份源码 / 31,991 行原生代码 / 17 项内嵌官方视觉资产，零网页套壳）× 机构级组合风险/对账/期权曲面/AI 副驾驶中台 × 预测市场 Phase 9 全栈机构级重构（13 个核心引擎超 4,000 行重构加固）× 影子盘实盘人工审批闭环与执行层槽位同源对齐**：自 `v0.35.0` 以来，PrismQuant 完成向 **Lumen OS 2.0** 原生多端量化生态的跨越；**Windows 11 原生桌面端本次作为「公开预览版（Public Preview）」随 `v0.40.0` 同步亮相**（持续高频打磨迭代，面向早期尝鲜与研究工作流体验，并非最终 GA 正式版），已实现 17 大设置分区与全套金融终端模块（含 Lumen OS 2.0 三市场共振作战墙、AI 副驾驶抽屉、极速聚光灯、交易大厅声效雷达、12 家官方原版高清券商图标、Win11 真亚克力/云母毛玻璃、120fps Skia GPU 动效与透明底 TradingView Lightweight Charts v5）；后端同步落地跨市场 Euler VaR/CVaR 风险归因、OPRA 真实期权链、实盘/纸盘对账引擎、预测市场 CLOB/Deribit/v2 账本/组合套利防爆加固以及加密 `meta_carry_4h` 6 槽多空对齐与美股 `allweather_hrp_dual_mom` 原生 12 槽还原，严守 90 天左轨研究纪律与 6 层实盘硬风控红线。

### Release Telemetry / 版本工程体量总览 (v0.35.0 → v0.40.0)
| Track / 维度 | Quantitative Footprint / 工程统计 |
|---|---|
| **Windows 11 Native Desktop — Public Preview (`desktop-win/PrismQuantDesktop/`)** | **71** source files · **31,991** LOC (`.NET 10 + Avalonia 11.3.23 + Skia GPU + FluentAvaloniaUI`) · **17** embedded assets (`12` official venue logos + TradingView v5 acrylic bridges) · `1` GitHub Actions preview release pipeline (`.github/workflows/desktop-win-release.yml`) |
| **Core Python Backend & Quant Engines (`quant_system/`)** | **37** existing modules upgraded (**`+5,411` / `-1,457` LOC**) + **2** new modules (`dashboard/routes_institutional.py`, `venues/moomoo_client.py`) + **1** desktop audit utility (`scripts/capture_desktop_audit.py`) |
| **Automated Verification (`tests/quant_system/`)** | **6** brand-new test suites (**43** new test functions across native desktop contracts, institutional APIs, terminal safety & Prediction Phase 9 security/pricing/ledger) + **6** existing prediction suites hardened |

---

### English Highlights (v0.40.0)

#### 1. PrismQuant Desktop for Windows 11 (Public Preview · `v0.40.0 Preview` · Lumen OS 2.0) (`desktop-win/PrismQuantDesktop/`, `.github/workflows/desktop-win-release.yml`)
> *Note: The Windows 11 native desktop client ships with `v0.40.0` as a **Public Preview** (`v0.40.0 Preview`), actively evolving alongside the production Web/CLI core; feedback and issue reports are welcomed.*
- **Zero-Web-Shell Native Engine (`.NET 10 + Avalonia 11.3.23 + Skia GPU + FluentAvaloniaUI`)**:
  - Built an end-to-end native Windows 11 desktop preview client (`12` views, `19` custom controls, `27` core services, `6` frosted modal dialogs) with **PerMonitorV2 4K HiDPI** vector rendering, user-selectable typography (`Segoe UI Variable` / `MiSans` / `Microsoft YaHei UI`), and dual-token security authentication (`pre_auth_token` before login, `csrf_token` post-login, with persistent Remember Username and non-intrusive compact login window).
  - **Lumen OS 2.0 Desktop Exclusives (`Views/LumenMissionControlView.cs`, `Controls/{SkiaResonanceCanvas,LumenCopilotDrawer,LumenSpotlightWindow}.cs`, `Services/AudioRadarService.cs`)**: Introduced the 120fps pure-Skia **Tri-Market Resonance Mission Control Wall**, live-context **Lumen Copilot Drawer**, quick **Spotlight Command & Order Preview**, zero-dependency in-memory PCM harmonic **Trading Floor Audio Radar**, and the **Monte Carlo Empirical Block Bootstrap Stress Lab** inside `ResearchView`.
  - **True Win11 Acrylic / Mica Dynamic Backdrop & High-Contrast Readability (`Themes/WorkstationStyles.axaml`, `MainWindow.cs`, `Services/MotionEngine.cs`)**: Engineered calibrated dual-theme translucency — Dark Acrylic (`#BD13161E` carbon base + `#B81B202B` deep-fog cards + boosted typography luminance) stays crisp even over pure-white background windows, while Light Acrylic (`#70E6EDF6` ice-mist base + `#C2FFFFFF` frosted cards + ink typography) delivers authentic glass depth. Eliminated light-theme invisible white-digit persistence by clearing transient foreground overrides (`ClearValue`) in `MotionEngine.AnimateNumericValue`, and added `ModalBlurHost` glass backdrop blur for all modal dialogs.
  - **120fps Skia GPU Motion & Desktop Ecosystem (`Services/{MotionEngine,NotificationCenterService,DesktopCacheService,WatchlistService,LocaleService,BackendHostService}.cs`, `Dialogs/{OnboardingWindow,CommandPaletteDialog,PrismDialog,KillResumeDialog,CodeViewerDialog}.cs`, `TickerBarWindow.cs`)**: Added 120fps spring/flyout transitions, live numeric tick animations, interactive icon micro-motion, a 4-category persistent **Notification Center** with DND toggle and flyout animation, a 5-step Win11 **First-Run Onboarding Wizard**, a floating **Desktop Ticker Bar**, `Ctrl+K` global Command Palette, **Minimize-to-System-Tray** background persistence, full live **ZH / EN bilingual hot-switching**, and automatic local `127.0.0.1:8770` backend engine lifecycle hosting.
- **Nine Full-Featured Workstation Modules**:
  - **Overview (`Views/HomeView.cs`)**: Domain-isolated US Equity & Crypto live status (`/api/status?venue=...`) displaying real paper/live positions (e.g., `SHY` shares & PnL), high-contrast `PAPER / LIVE` mode pills, official venue logo quick-switchers, customizable Bento card layout, and animated portfolio telemetry.
  - **Market Analytics (`Views/MarketView.cs`)**: Professional financial-terminal layout featuring US 12-sector heatmaps & Crypto sector matrices, real-time S&P 500 / Nasdaq-100 / Dow / Gold / 20Y Treasury / BTC trend cards, contribution waterfalls, and the H19 US Fundamental + Momentum Top-20 leaderboard.
  - **Charts & Trading Terminal (`Views/TradeView.cs`, `Assets/lightweight-charts.v5.js`, `tv_kline_chart.html`, `tv_line_chart.html`)**: Acrylic-adapted **TradingView Lightweight Charts v5** paired with native 120fps Skia rendering; expanded `160+` US Equity / ETF / Crypto symbol annotation dictionary (including `SPCX -> SpaceX` and automatic `USDT/USDC/USD` suffix stripping for tokenized equity perpetuals like `QQQUSDT` / `NVDAUSDT`); tailored **US L1 NBBO** vs high-frequency **Crypto L2 Order Book** views; right-click customizable watchlist (pin, reorder, add/remove with local persistence); quick-order toggle and native confirmation dialogs.
  - **Perpetual Futures Desk (`Views/PerpsView.cs`)**: Full Alpha-X asymmetric convexity telemetry, Crypto Major vs TradFi Perp domain switching, isolated-margin liquidation buffer gauges, and real-time position monitoring.
  - **Quantitative Research OS (`Views/ResearchView.cs`, `Services/DesktopCacheService.cs`)**: Six complete sub-modules (Cross-Section & Rotation, Factor Lab with double-click AI elite factor evaluation, High-Fidelity Backtest, Regime & Microstructure, Strategy & CTA, AI Central Dispatcher & Shadow Paper), accelerated by parameter-keyed local pre-warm caching and frosted loading overlays. Upgraded the 7-stage autonomous loop panel to lock onto active `running` stages with automatic 3-second progress polling, and added a complete **Shadow-to-Live Candidate Human Approval** workflow (`Inspect Recipe` / `Approve` / `Reject` + double-click review modal).
  - **Prediction Market Terminal (`Views/PredictionView.cs`)**: Route A multi-pillar event cards, Positive-Edge filtering, live 19-instrument Deribit option-surface view, and full bilingual original-English / translated-Chinese event switching (`OnLocaleChanged`).
  - **Institutional Risk & Live Logs (`Views/RiskView.cs`, `Views/LogsView.cs`)**: Cross-domain portfolio risk contribution, Euler VaR/CVaR & stress scenarios, 6-layer hard risk gate diagnostics, structured filterable logs, and native **Emergency Stop (Kill Switch)** trigger & multi-step resume dialogs.
  - **17-Section Settings Studio (`Views/SettingsView.cs`, `Services/VenueBrandLogos.cs`, `Controls/MarkdownViewerControl.cs`)**: 1:1 parity with and enhancements beyond the Web Dashboard using **Scoped Patch** per-section saving (preventing false 403 triggers against the 90-day left-track freeze guard). Embeds **12 authentic high-resolution official venue PNG logos** (4 US brokers + 7 Crypto exchanges + Polymarket); adds **Charles Schwab 7-day OAuth2 token health bar & live countdown** (`system.schwab_token_health`); dynamically populates 2026 flagship LLM presets directly from `/api/settings` (`gemini-4-neon`, `gemini-4-hydrogen`, `gpt-6.2-astra`, `deepseek-v4-pro`, `DeepSeek-V4.1-Flash`, `claude-opus-5.5`, `qwen4-max`); provides a native Windows file picker for custom third-party `.py` strategies; exposes all **69 Developer Control Center parameters** across 6 groups (`param_specs` dict parsing); renders User Manuals and `CHANGELOG.md` via native **MarkdownViewerControl** rich-text views; and wires GitHub release channel verification to `POST /api/system/update/check` & `GET /api/system/update/status`.
- **Automated Windows Desktop Release CI (`.github/workflows/desktop-win-release.yml`)**: Added dedicated Windows x64 `.NET 10` build, native contract test, and artifact packaging workflow for streamlined desktop distribution.

#### 2. Institutional Desktop Backend APIs, Shadow Approval & Terminal Safety (`dashboard/routes_institutional.py`, `dashboard/routes_research_os.py`, `research_os/shadow_paper_bridge.py`, `trading_terminal/service.py`, `venues/moomoo_client.py`)
- **Six New Institutional Endpoints (`dashboard/routes_institutional.py`)**:
  - `GET /api/risk/portfolio-analytics`: Unified cross-market position exposure and realized PnL attribution (strict zero-synthetic-data policy — disables hardcoded covariance/VaR priors when aligned multi-asset daily return history is unavailable).
  - `GET /api/reconcile/status` & `POST /api/reconcile/run`: Real-time live-vs-paper position reconciliation detecting matched, drifted, and orphan holdings with tamper-evident audit logging.
  - `GET /api/options/chain`: Real Schwab OPRA options snapshot Greeks, implied volatility skew surfaces, and 20-day realized volatility (`RV20`) comparison.
  - `GET /api/crypto/carry-overview`: Consolidated funding carry & basis telemetry across crypto venues.
  - `POST /api/copilot/chat`: Context-aware Quant Copilot endpoint injecting live active view/venue state with smart proxy routing across local Ollama native `/api/chat` and OpenAI-compatible APIs.
- **Shadow-to-Live Candidate Human Approval Gate (`shadow_paper_bridge.py`, `routes_research_os.py`)**: Added `ShadowPaperBridge.decide_live_candidate(candidate_id, decision, note)` and CSRF-protected `POST /api/research/shadow/decide-candidate`, requiring explicit confirmation and `gate_passed` validation while atomically recording audit trails (`reviewed_at_utc`, `reviewed_by`, `requires_human_unlock`) without ever bypassing 6-layer hard risk or auto-submitting live orders.
- **Trading Terminal Execution Hardening (`trading_terminal/service.py`, `routes_trading_terminal.py`, `+490` LOC)**: Rejected unimplemented advanced order execution flags fail-closed, prohibited live order sizing from paper equity, clearly flagged non-executable previews, and added EMS order preview validation.
- **Broker Expansion (`venues/moomoo_client.py`, `venues/factory.py`)**: Added Futu/Moomoo OpenD broker adapter scaffolding and factory registration alongside Schwab, IBKR, Alpaca, and Tradier.

#### 3. Prediction Market Phase 9 — Full-Stack Institutional Rebuild & Zero-Trust Security (`quant_system/prediction/` — 13 Engines Rebuilt, `+4,000+` LOC)
- **Zero-Trust CLOB Live Execution & EIP-712 Hardening (`clob_live_executor.py` `+919` LOC, `risk_gates.py` `+233` LOC, `routes_security.py`)**: Enforced hard `$50` per-order live stake ceiling across both API routes and risk gates (eliminating advisory bypasses); removed all synthetic/fake orderbook fallbacks and enforced strict real-book freshness, depth, and price-deviation checks; hardened EIP-712 order signing with maker-address validation, fee-rate checks, signature-type verification, and exact `tick_size` quantization; isolated Polymarket private keys strictly inside PrismVault with zero environment-variable fallback.
- **Deribit Options Surface Pricing & Barrier L2 Recorder (`deribit_options_pricer.py` `+529` LOC, `l2_tick_recorder.py` `+416` LOC)**: Upgraded one-touch binary pricing with true spot drift and Broadie-Glasserman-Kou (BGK) discrete monitoring correction; refined zombie-contract filtering (retaining zero-volume contracts with live OI and bid quotes, prioritizing OTM no-arbitrage pricing and failing closed); tightened question regex to reject range/race false matches and propagate expiry to VRP; hardened Barrier L2 recorder to skip incomplete depth rows, compute Top-5 book statistics, and stream tails via bounded `deque`.
- **v2 Prediction Ledger, Cross-Coin High-Beta Lock & Combinatorial Arb Safeguards (`prediction_ledger.py` `+720` LOC, `combinatorial_arb.py` `+331` LOC, `calibration_engine.py` `+267` LOC)**: Built v2 ledger accounting for authentic Polymarket taker fees, Polygon gas, and early-exit slippage, backed by concurrent `FileLock` and clean archive rollover (plus read-only archive inspection routes blocking path traversal). Abolished blind arbitrage settlement by enforcing locked-profit & full-fee verification while blocking pseudo-complete sets and unnested calendar baskets. Added a **Cross-Coin High-Beta Hard Lock** eliminating correlated BTC/ETH drawdown blowups, and upgraded calibration with per-pillar isolation, causal sorting, circuit breakers, block bootstrap, and early-exit Brier backfill.
- **Binance Prediction Guard, Dual WS Feed & Auto-Runner Reliability (`binance_prediction_client.py` `+453` LOC, `dual_ws_feed.py` `+197` LOC, `auto_runner.py` `+158` LOC, `slow_lp_maker.py`, `superforecaster.py`, `tail_carry.py`)**: Added Binance prediction market-ban guards, reconciliation freeze, and corrupt-WAL tamper protection (blocking arbitrary `cid` clears); added WebSocket pong-timeout reconnect book-clearing, crossed-book rejection, and event debouncing; added `auto_runner` reentrancy locking and sell-slippage monitoring; upgraded `slow_lp_maker` with min-size, dynamic tick, and shadow flags; added offline no-LLM baseline to `superforecaster` and locked `tail_carry` to observe-only.

#### 4. Execution-Layer Mathematical Parity & Slot Alignment (`prism_core/alpha_x/{execution_fsm.py,crypto_runner.py}`, `runtime_config.py`)
- **Crypto `meta_carry_4h` Multi-Leg Slot Parity**: Added an optional `max_slots_override` parameter to `ConvexityExecutionFSM.try_open_from_signal` and passed `max_slots_override=6` exclusively for the `meta_carry_4h` long/short hedged cycle (matching its solver's `eff_n ≈ 6` breadth while preserving strict `1`-slot recovery-probe, `2`-slot `< $200` micro-equity, and `3`-slot directional-strategy hard caps, plus all 7 `FuturesRiskGuard` locks).
- **US Equity `allweather_hrp_dual_mom` Native 12-Slot Preservation**: Prevented stale legacy `risk_overrides.max_positions <= 3` entries in `user_config.json` from silently crushing `allweather_hrp_dual_mom`'s native `max_positions = 12` diversified allocation inside `apply_developer_overrides_to_settings` (while still honoring explicit larger overrides and preserving left-track freeze discipline).

---

### 中文核心更新亮点 (v0.40.0)

#### 1. PrismQuant Windows 11 原生桌面端 — 公开预览版（`v0.40.0 Preview` · Lumen OS 2.0）（`desktop-win/PrismQuantDesktop/`，`.github/workflows/desktop-win-release.yml`）
> *说明：Windows 11 原生桌面端随 `v0.40.0` 同步推出的是 **公开预览版（Public Preview）**，非最终 GA 正式版；将持续高频迭代优化视觉与多屏交互体验，欢迎反馈建议与 Issue。*
- **彻底告别网页套壳的原生桌面内核（`.NET 10 + Avalonia 11.3.23 + Skia GPU + FluentAvaloniaUI`）**：
  - 全量原生预览版工程覆盖 **71 份源码文件、31,991 行代码**（`12` 个工作台视图、`19` 个自研原生控件、`27` 个核心服务、`6` 个原生毛玻璃模态框），支持 **PerMonitorV2 4K HiDPI** 矢量化清晰渲染、系统字体自由切换（Segoe UI Variable / MiSans / 微软雅黑）与双级安全令牌登录体系（登录前 `pre_auth_token` / 登录后 `csrf_token`，支持记住用户名与紧凑居中登录门户）。
  - **Lumen OS 2.0 桌面端专属能力（`LumenMissionControlView`, `SkiaResonanceCanvas`, `LumenCopilotDrawer`, `LumenSpotlightWindow`, `AudioRadarService`）**：首发 120fps 纯 Skia **三市场共振作战墙（Mission Control）**、带实时盘面上下文的 **Lumen AI 副驾驶侧栏抽屉**、极速 **Spotlight 聚光灯与闪电下单预览**、零外部 WAV 依赖纯内存 PCM 谐波合成**交易大厅声效雷达**，并在研究台新增 **蒙特卡洛经验块自助压力测试室**。
  - **真·Win11 亚克力/云母毛玻璃视觉体系与高对比易读性调校（`WorkstationStyles.axaml`, `MainWindow.cs`, `MotionEngine.cs`）**：精调深浅双模式黄金透光度——深色亚克力（74% 碳墨压暗基座 `#BD13161E` + 72% 深雾卡片 `#B81B202B` + 提亮文字层级）在背后垫纯白高对比窗口时依旧锐利可读；浅色亚克力（44% 清透冰雾底 `#70E6EDF6` + 76% 磨砂白卡 `#C2FFFFFF` + 深墨字色）还原通透玻璃质感。根治浅色模式下数值跳动动画结束后白字焊死隐身缺陷，全弹窗接入 `ModalBlurHost` 亚克力背景虚化。
  - **120fps Skia GPU 动效与桌面原生生态（`MotionEngine`, `NotificationCenterService`, `DesktopCacheService`, `WatchlistService`, `OnboardingWindow`, `TickerBarWindow`, `CommandPaletteDialog`）**：实装 120fps 弹出菜单/数值变动/导航图标微动效；内置 **4 分类持久化通知中心**（含免打扰 DND 与滑落淡入动画）、**Win11 5 步出厂引导向导**、独立悬浮**实时盯盘条**、`Ctrl+K` 全局命令面板、**关闭窗口留存系统托盘后台运行**、全界面中英文实时无刷新热切换，以及本地 `127.0.0.1:8770` 量化引擎自动托管。
- **九大专业金融终端模块（全面覆盖并超越 Web 看板，向同花顺 / Wind / Bloomberg 终端体验演进）**：
  - **首页总览（`HomeView`）**：分域拉取美股/加密真实持仓（完整展示模拟盘 `SHY` 持仓与实时盈亏），顶栏高对比 **`模拟盘 · PAPER / 实盘 · LIVE`** 胶囊与官方券商 Logo 渠道直达，支持首页模块自定义排布与实时数字变动动画。
  - **市场分析中心（`MarketView`）**：美股 12 大行业板块热力图 / 加密主流板块矩阵、纳指/标普/道指/黄金/20 年美债/BTC 实时走势卡、涨跌贡献瀑布图与 H19 美股基本面+动量 20 强榜单。
  - **图表与交易终端（`TradeView`, `Assets/lightweight-charts.v5.js`）**：亚克力透明底魔改 **TradingView Lightweight Charts v5** + 原生 120fps Skia K 线引擎；扩容至 **160+ 美股/ETF/加密标的中文大词典**（含 `SPCX -> SpaceX` 以及 `QQQUSDT / NVDAUSDT` 等加密美股衍生品自动剥离后缀回查美股注释）；独立定制**美股 L1 NBBO 盘口**与**加密高频 L2 盘口**；右键自定义自选股（置顶/排序/增删持久化）与快速下单开关。
  - **永续合约终端（`PerpsView`）**：Alpha-X 非对称凸性引擎全貌、加密主流与传统资产映射切换、逐仓强平安全边际仪表与多空仓位实时追踪。
  - **量化研究操作系统（`ResearchView`, `DesktopCacheService`）**：完整六大子工作台（截面与轮动、因子实验室含 AI 精选因子双击评测、高保真回测、体制与筹码、策略与 CTA、AI 调度与影子盘），配参数级本地预热缓存与磨砂加载动画告别冷启等待；7 阶段自主闭环精准锁定 `running` 阶段并开启 3 秒进度自动轮询；打通**影子盘晋级实盘候选队列人工审批闭环**（标题栏直达「查看配方」「审批通过」「驳回」及双击审批弹窗）。
  - **预测市场终端（`PredictionView`）**：Route A 多支柱事件卡片簿、仅看正 Edge 过滤、实时 19 条 Deribit 期权曲面，以及全套英文原题/中文翻译实时双语切换。
  - **机构风控与实时日志（`RiskView`, `LogsView`）**：跨市场持仓风险贡献、Euler VaR/CVaR 与压力测试、6 层硬风控门禁状态、结构化彩色日志与原生「紧急停止（Kill Switch）」确认/解除流程。
  - **17 分区全局设置中心（`SettingsView`, `VenueBrandLogos`, `MarkdownViewerControl`）**：采用**按分区增量提交（Scoped Patch）**彻底避开 90 天左轨冻结误拦截；内嵌 **12 家券商与交易平台官方原版高清 PNG Logo**（美股 4 大券商 + 加密 7 大交易平台 + Polymarket 预测市场）；新增**嘉信理财 7 天 OAuth2 令牌健康度进度条与实时倒计时**；100% 动态读取后端 **2026 旗舰 LLM 模型清单**（`gemini-4-neon`、`gemini-4-hydrogen`、`gpt-6.2-astra`、`deepseek-v4-pro`、`DeepSeek-V4.1-Flash`、`claude-opus-5.5`、`qwen4-max`）；支持 Windows 原生文件选择器导入第三方 `.py` 策略；完整亮出开发者自由控制中心 **6 大分组共 69 项底层参数**；使用手册与 `CHANGELOG.md` 升级为原生 Markdown 富文本阅读器；修复发布通道更新校验（`POST /api/system/update/check` + `GET /api/system/update/status`）。
- **Windows 桌面端 CI/CD 自动构建流水线（`.github/workflows/desktop-win-release.yml`）**：新增 Windows x64 `.NET 10` 自动编译、原生契约测试与发布包打包流水线。

#### 2. 机构级桌面后端中台、影子盘审批与下单终端安全加固（`routes_institutional.py`, `routes_research_os.py`, `shadow_paper_bridge.py`, `trading_terminal/service.py`, `venues/moomoo_client.py`）
- **新增 6 条机构级后端 API（`dashboard/routes_institutional.py`）**：
  - `GET /api/risk/portfolio-analytics`（跨市场统一持仓敞口与实际盈亏拆解，严格零合成数据——未接入对齐历史日收益矩阵时主动禁用硬编码协方差/VaR先验）；
  - `GET /api/reconcile/status` & `POST /api/reconcile/run`（实盘与纸盘持仓漂移实时对账及防篡改审计落盘）；
  - `GET /api/options/chain`（嘉信 OPRA 真实期权链 Greeks、隐含波动率偏斜曲面与 20 日实现波动率 `RV20` 对比）；
  - `GET /api/crypto/carry-overview`（多所加密资金费率与基差总览）；
  - `POST /api/copilot/chat`（携带当前视图与渠道实时上下文的量化副驾驶接口，支持本机 Ollama 原生 `/api/chat` 与 OpenAI 兼容协议智能路由）。
- **影子盘实盘候选人工审批接口（`shadow_paper_bridge.py`, `routes_research_os.py`）**：新增 `ShadowPaperBridge.decide_live_candidate()` 与受 CSRF 保护的 `POST /api/research/shadow/decide-candidate`，强制校验确认标记与 `gate_passed`，原子落盘审核留痕且绝不绕过 6 层硬风控自动发实盘单。
- **独立下单终端安全加固（`trading_terminal/service.py` `+490` 行）**：未实现高阶委托类型一律 Fail-Closed 拒绝；实盘模式严禁按纸盘净值定容；预览态清晰标注可执行性与 EMS 校验。
- **券商扩展（`venues/moomoo_client.py`, `venues/factory.py`）**：新增富途/Moomoo OpenD 美股客户端适配层并接入券商工厂。

#### 3. 预测市场 Phase 9 全栈机构级重构与零信任加固（`quant_system/prediction/` 13 个引擎超 4,000 行重构 + 3 套全新 P9 回归测试）
- **CLOB 实盘执行器与 EIP-712 零信任防线（`clob_live_executor.py` `+919` 行、`risk_gates.py` `+233` 行、`routes_security.py`）**：接口层与风控层双重锁死实盘单笔 `<= $50` 硬上限并封堵仅建议态绕过；彻底移除假盘口回退，强制真实盘口新鲜度、深度与价格偏离校验；严格验证 EIP-712 Maker 地址、费率、签名类型与 `tick_size` 量化；Polymarket 私钥严格隔离在 PrismVault 禁止环境变量回退。
- **Deribit 期权曲面定价与 Barrier L2 录盘（`deribit_options_pricer.py` `+529` 行、`l2_tick_recorder.py` `+416` 行）**：一触式期权引入真实现货漂移与 BGK 离散监测修正；优化僵尸合约筛选（保留零成交但具备真实 OI 与买盘报价的合约，优选 OTM 无套利并 Fail-Closed）；正则封堵区间/竞速类误匹配并向 VRP 透传到期时间；Barrier L2 录盘跳过缺档脏行，提供 Top-5 深度统计与定长 `deque` 流式读取。
- **v2 预测账本、跨币高 Beta 硬锁与组合套利防爆（`prediction_ledger.py` `+720` 行、`combinatorial_arb.py` `+331` 行、`calibration_engine.py` `+267` 行）**：v2 账本真实扣除 Polymarket Taker 费率、链上 Gas 与提前离场滑点，支持并发文件锁与洁净归档切换（含防路径穿越只读归档接口）；废除盲结算，套利篮子强制锁利扣费校验并拦截伪完备集与非嵌套日历；新增**跨币高 Beta 硬锁**彻底封堵 12-03 BTC/ETH 同步爆仓模式；校准引擎按支柱隔离、因果排序、熔断保护、Block Bootstrap 并支持提前离场 Brier 回填。
- **币安预测客户端、双 WS 流与自动化运行器可靠性（`binance_prediction_client.py` `+453` 行、`dual_ws_feed.py` `+197` 行、`auto_runner.py` `+158` 行、`slow_lp_maker.py`, `superforecaster.py`, `tail_carry.py`）**：币安预测补齐市场禁令守卫、对账冻结与损坏 WAL 防篡改保护（阻止任意 `cid` 清空）；双 WS 增补 Pong 超时重连清盘、倒挂盘口拦截与去抖；`auto_runner` 增加重入锁与卖单滑点聚焦；`slow_lp_maker` 补全最小下单额、动态 Tick 与影子标识；`superforecaster` 增加离线无 LLM 基线，`tail_carry` 锁定只读观察。

#### 4. 执行层数学同源性与槽位对齐修复（`execution_fsm.py`, `crypto_runner.py`, `runtime_config.py`）
- **加密 `meta_carry_4h` 多空对冲 6 槽完整落地**：在 `ConvexityExecutionFSM.try_open_from_signal` 增加可选 `max_slots_override`，仅对 `meta_carry_4h` 多空对冲同源周期传入 `6` 槽以匹配其 `eff_n ≈ 6` 有效分散宽度（单边策略仍铁律锁 `3` 槽、熔断爬坑锁 `1` 槽、小资金 `< $200` 锁 `2` 槽，全量 7 道 `FuturesRiskGuard` 红线纹丝不动）。
- **美股 `allweather_hrp_dual_mom` 原生 12 槽还原**：在 `apply_developer_overrides_to_settings` 中自动忽略历史残留的 `risk_overrides.max_positions <= 3` 覆写，避免宽分散全天候组合被旧配置截断（显式大槽位覆写仍完全生效，严守 90 天左轨研究纪律）。

---

## [v0.35.0] — 2026-12-18 · `[Right-Track Route A (Delta-Neutral Carry & SEC Form 4/8-K Event Alpha), Route B (Almgren-Chriss & AS-OFI Execution Alpha Lab), Full-Repo 12-P0 Red-Team Hardening & 233 KB Frontend Diet · 右轨 A 路线资金费率收租与 SEC 事件驱动 × B 路线微结构执行实验室 × 全仓 12 项 P0 红队止血与前端 233 KB 瘦身]` · **Lumen OS 1.5**

> [!NOTE]
> **Right-Track Dual Innovation (Route A + Route B) + Full-Repository Adversarial Red-Team Hardening (12 P0 Fixes) + 233 KB Frontend Diet (`1.75 MB -> 1.51 MB`, 0 WARN / 0 FAIL) / 右轨双线创新（A 路线 + B 路线）× 全仓 12 项 P0 红队对抗止血 × 前端 233 KB 大瘦身**：在不触碰左轨 90 天冻结模拟盘策略逻辑的前提下，落地 Delta-Neutral 加密资金费率收租引擎与三所周期校验跨所扫描（`H_MS08`）、SEC Form 4 XML 高管真买入 + 只读 LLM 8-K 结构化抽取与事件驱动引擎（`H_MS09`）、Almgren-Chriss 最优轨迹 + Avellaneda-Stoikov × OFI 保留价驱动状态机 + Perold 四维实施落差队列回放实验室；并在发版前完成四路独立红队对抗审计与全面止血，彻底修复未认证重置、5xx 误删 WAL、OKX `ct_val` 回退、全永续 30x 封顶、Multi-Pod OOS 窥探、Execution Alpha L2 前视与队列双扣、DOM XSS、美股 2 分钟热切换死循环与 Windows PID 复用误附着等全部高危隐患，新增 12 套离线专杀回归测试全部通过。

### English Highlights (v0.35.0)
1. **Route A — Delta-Neutral Funding Carry & SEC Form 4 / 8-K Event-Driven Alpha (`research_os/delta_neutral_carry_engine.py`, `prism_core/alpha_x/cross_venue_funding_arb.py`, `altdata/sec_event_extractor.py`, `research_os/sec_event_alpha_engine.py`, `configs/hypothesis_registry.yaml`)**
   - **Delta-Neutral Carry Engine (`H_MS08`) & Verified 3-Venue Scanner**: Built a strictly causal 1:1 spot-long / perp-short funding carry engine (`1.5×` capital occupancy, `24/48 bps` friction, isolated 2× short `+25%` rebalance & `+45%` liquidation risk modeling, and `>= 4d` CSCV purge/embargo). Upgraded Binance/Bybit/OKX `premium_index()` adapters to expose verified `funding_interval_sec` (`3600/7200/14400/28800`), rejecting unverified intervals from `eligible=True` and charging adverse entry spread under a `1.5×` cross-venue capital multiplier.
   - **SEC Form 4 Open-Market XML Parser & Read-Only LLM 8-K Extractor (`H_MS09`)**: Parses official Form 4 XML exclusively for open-market `'P'/'S'` transactions (filtering option/award noise), records reporting-owner CIK/name for true multi-insider cluster deduplication (`>= $25k` minimum per buy), rejects XML `<!DOCTYPE`/`<!ENTITY` & bounded-decompresses gzip, enforces `available_date = filed_date + 1 day` at parser/warehouse/engine boundaries, and orders 8-K deterministic classification negative-first while locking `RESTATEMENT` (Item `4.02`/`2.06`) against LLM prompt-injection override.
   - **14 Pre-Registered Hypotheses & De-Biased Multi-Pod Blueprint (`hypothesis_registry.py`, `multi_pod_service.py`)**: Expanded the registry to 14 hypotheses (`+H_MS08`, `+H_MS09`) with parameter-hashed EDFS `trial_id`s (closing same-day re-run gaming), strict IS-only (first 80%) pod ranking & correlation selection (eliminating OOS selection lookahead), mandatory `SURVIVED` + non-bankrupt filtering into `excluded_pods`, and dynamic `365.0` vs `252.0` annualization.
2. **Route B — Execution Alpha Microstructure Engine & Queue-Aware Perold IS Lab (`research_os/adaptive_execution_policy.py`, `research_os/cta_execution.py`, `research_os/execution_alpha_bench.py`, `prism_core/alpha_x/queue_sim.py`)**
   - **Almgren-Chriss Trajectory & Reservation-Price-Driven AS × OFI Policy**: Implemented numerically stable closed-form Almgren-Chriss schedules and a 5-state quote engine where the Avellaneda-Stoikov × OFI `reservation_price` directly drives spread offsets and state transitions (`PROTECTIVE_IOC` always first-priority zero-queue bypass; `Decimal` exact `tick_size` Post-Only quantization on locked books; positive-price dynamic precision for micro-priced assets; explicit `crossed_book_detected` handling; signed-exposure correlation clustering preserving hedged long/short pairs; timing-window guard enforcement).
   - **De-Watered Queue-Aware Perold 4D IS Benchmark**: Compares `NAIVE_TAKER`, `STATIC_POST_ONLY`, `UNIFORM_TWAP`, and `ADAPTIVE_AS_OFI_MAKER` on real `QueueAwarePerpSimulator` flows with symmetrized historical L2 depth (zero future `depth_ofi` leakage), strict bar-close TWAP fallback, unified single queue deduction (fixing double-deduction/shallow-breach deadlock), authentic causal markout adverse selection, enforced AC slicing at `$5k`, and independent Perold identity cross-checks.
3. **Full-Repository Red-Team Security, Execution & Reliability Hardening (`dashboard/{server.py,auth.py,routes_security.py,routes_research_os.py,routes_trading_settings.py,autopilot_orchestrator.py}`, `venues/`, `broker/live_broker.py`, `risk/gate.py`, `crypto_derivs/futures_risk_guard.py`, `engine/runner.py`, `prism_core/alpha_x/crypto_runner.py`, `ops/init_supervisor.py`, `research_os/service.py`)**
   - **Auth, CSRF & Live Gate Locks**: Separated unauthenticated `pre_auth_token` from post-login `csrf_token`; blocked unauthenticated Web `/api/auth/factory-reset` (`403`) when admin lock is enabled; enforced `live_gate.live_unlocked` on `/api/prediction/live-mode`, `paper_freeze_baseline.json` write guards on `/api/execution-mode` & `/api/settings`, official HTTPS venue host whitelists in `api_scope_auditor.py`, and SSRF host filtering in `audit-verify`.
   - **Broker, Perps & Risk-Gate Fail-Closed**: Reclassified HTTP `5xx`/`408` as `"network"` (preventing WAL intent deletion on 502/504); enforced global `HARD_MAX_LEVERAGE = 30` across all 7 perp adapters; made OKX `ct_val` metadata and Bybit UTA isolated-margin enforcement fail-closed; reordered `flatten_position` to close before canceling protective stops; added `math.isfinite` / `equity <= 0` / `NaN` guards across `RiskGate`, `FuturesRiskGuard`, and `LiveBroker` (`available_cash()` + atomic WAL persistence); fixed `crypto_runner` slow-loop FSM rollback on live exit sync failure and `_CryptoKillMonitor` 429 backoff.
   - **Daemon & Caching Reliability**: Fixed the US equity paper runner 2-minute hot-reload loop when `--venue schwab` ran alongside `venue="binance"` in `user_config.json`; added Win32 `QueryFullProcessImageNameW` / `/proc` PID-reuse verification in `init_supervisor.py` so stale PIDs reused by unrelated processes are never attached or killed; fixed `research_os/service.py` cache keys with `(resolved_warehouse_path, mtime_ns, size, n_trials_dsr)` and atomic temp-file writes; split heavy Route A/B refreshes to CSRF-protected POST endpoints; fixed Autopilot `ok=False` failure/backoff accounting and `superforecaster.py` `$`-anchored currency translation.
4. **Frontend DOM XSS Elimination, 233 KB JS Diet & Tooling (`dashboard/{i18n.js,locales/en_backend_rules.json,research_os.js,styles.css}`, `pyproject.toml`)**
   - Extracted 3,100 lines of `localizeBackendText` & locale overrides into lazy-loaded `/static/locales/en_backend_rules.json`, shrinking `i18n.js` from `357 KB -> 113.8 KB` and total dashboard JS from `1,747,270 B -> 1,513,676 B` (**0 WARN / 0 FAIL / 1,124 DOM keys 0 missing**).
   - Eliminated all 35 inline `onclick=` DOM XSS vectors in `research_os.js` via scoped event delegation, restored readable Route B source code, fixed `.ros-m3-tile` CSS collision, and codified `[tool.ruff]` lint rules in `pyproject.toml`.

### 中文核心更新亮点 (v0.35.0)
1. **右轨 A 路线：Delta-Neutral 加密资金费率收租 × SEC Form 4/8-K 事件驱动（`delta_neutral_carry_engine.py`, `cross_venue_funding_arb.py`, `sec_event_extractor.py`, `sec_event_alpha_engine.py`, `configs/hypothesis_registry.yaml`）**
   - **期现收租引擎（`H_MS08`）与三所周期校验跨所扫描**：构建 1:1 现货多 + 永续空严格因果回测引擎（`1.5×` 资本占用、真实摩擦、2× 逐仓空头 `+25%` 再平衡与 `+45%` 强平风险建模、`>= 4 天` CSCV Purge）；为 Binance / Bybit / OKX 适配器补齐真实 `funding_interval_sec` 透出，缺失周期禁止标 `eligible=True`，并计入不利开仓价差与 `1.5×` 跨所保证金占用。
   - **SEC Form 4 XML 高管真买入解析 & 只读 LLM 8-K 抽取（`H_MS09`）**：仅计公开市场 `'P'/'S'` 真买卖并保留高管 CIK/姓名做真集群去重（单笔 `>= $25k`），全链路强锁 `available_date = filed_date + 1 天`，拒绝 XML `<!DOCTYPE`/`<!ENTITY` 并限容解压 gzip；重排 8-K 确定性规则为全面负面优先并锁定 `RESTATEMENT`（Item `4.02`/`2.06`）禁止 LLM 覆写。
   - **14 条预注册先验假说库与去前视 Multi-Pod 蓝图（`hypothesis_registry.py`, `multi_pod_service.py`）**：假说库扩容至 14 条（`+H_MS08`, `+H_MS09`），EDFS 试错账本 `trial_id` 纳入参数哈希防同日刷分；Multi-Pod 严格改用 IS 前 80% 样本选 Pod 根除 OOS 窥探，强制执行 `SURVIVED` + 非破产过滤并按真实日历动态切换 `365.0` / `252.0` 年化。
2. **右轨 B 路线：Execution Alpha 微结构执行与 Perold 四维 IS 队列实验室（`adaptive_execution_policy.py`, `cta_execution.py`, `execution_alpha_bench.py`, `queue_sim.py`）**
   - **Almgren-Chriss 最优轨迹 & 保留价驱动 AS × OFI 五态报价机**：让 `reservation_price` 真实驱动挂单价偏移与状态迁移，保命止损 `PROTECTIVE_IOC` 永居首位零排队；`Decimal` 精确贴合锁盘 `tick_size` 网格、微价资产动态精度防负数/归零、倒挂盘口显式告警、带符号敞口聚类绝不错杀多空对冲配对，并接入高危时段护栏。
   - **去水版队列排位四算法回放实验室**：对称化历史 L2 深度斩断未来 `depth_ofi` 泄漏，修正 `UNIFORM_TWAP` 步末收盘结算，统一单一队列扣减根治精确触价双扣与浅击穿死锁，取消逆向选择 `0.055` 放水与 `$5k` AC 切片旁路，并以独立成交/未成交账本交叉校验 Perold 四维恒等式。
3. **全仓 12 项 P0 红队安全、风控与运维可靠性止血（`server.py`, `auth.py`, `routes_security.py`, `api_scope_auditor.py`, `venues/`, `live_broker.py`, `risk/gate.py`, `futures_risk_guard.py`, `runner.py`, `crypto_runner.py`, `init_supervisor.py`, `service.py`, `routes_research_os.py`, `autopilot_orchestrator.py`, `superforecaster.py`）**
   - **认证与实盘门禁加固**：未登录态剥离全站 `csrf_token` 改发独立 `pre_auth_token`，管理员锁开启时拦截未认证 Web `/api/auth/factory-reset`（403）；`/api/prediction/live-mode` 强制检查 `live_unlocked`，`/api/execution-mode` 与 `/api/settings` 接入 90 天左轨冻结守卫，`api_scope_auditor` 强制官方 HTTPS 域名白名单防密钥外发，`/api/kill` 降级失败绝不谎报 `paper`。
   - **券商/永续/风控 Fail-Closed**：HTTP `5xx`/`408` 改归类 `network` 防 `LiveBroker` 遇 502/504 误删 WAL；7 家永续适配器全线硬顶 `30x`；OKX 缺 `ct_val` 与 Bybit UTA 切逐仓失败均 Fail-Closed 拒单；`flatten_position` 改为先平后撤；全风控入口封死 `NaN`/`Inf`/`equity<=0` 穿透并补齐 `LiveBroker.available_cash()`；修复 `crypto_runner` 慢循环平仓失败回滚、急停监控退避防 429 与 `CryptoLiveGate >= 5` 笔模拟成交硬门槛。
   - **守护进程与中台缓存根治**：根治美股 `--venue schwab` 模拟盘在主渠道为 `binance` 时每 2 分钟无限热切换重建引擎的死循环；在 `init_supervisor.py` 增加 Win32 `QueryFullProcessImageNameW` / `/proc` 进程映像核验，彻底防止 OS PID 复用误附着或误杀无关软件；`service.py` 缓存键纳入 `(warehouse_path, mtime_ns, size, n_trials_dsr)` 与唯一临时文件原子落盘；将重算与跨所扫盘迁至受 CSRF 保护的 POST 路由；修复 Autopilot `ok=False` 假绿灯与 `superforecaster.py` 将 `15m/3M/100m` 误译为百万美元的缺陷。
4. **前端 DOM XSS 清零、233 KB 大瘦身与门禁固化（`i18n.js`, `locales/en_backend_rules.json`, `research_os.js`, `styles.css`, `pyproject.toml`）**
   - 无损抽离 `i18n.js` 3,100 行正则与多语覆写至按需懒加载的 `locales/en_backend_rules.json`，9 个 JS 总量由 `1,747,270 B` 直降至 **`1,513,676 B`（0 WARN · 0 FAIL · 1,124 DOM 键 0 未定义）**；清零 `research_os.js` 全部 35 处内联 `onclick=` DOM XSS 并还原可读源码；修复 `.ros-m3-tile` 全局 CSS 撞名；在 `pyproject.toml` 固化 `[tool.ruff]` 规则。

---

## [v0.34.0] — 2026-12-17 · `[Full-Stack PIT Non-Kline AltData Base, TradFi 7x24 Shadow-Perp L2 Probe, Dual-Core Orthogonal Paper Parity & Daily Paper-vs-Backtest Drift Monitor · 五大 PIT 非 K 线数据底座 × 币安美股永续 7×24 L2 探针 × 正交双核同源模拟盘合体 × 双域执行漂移监控]` · **Lumen OS 1.5**

> [!NOTE]
> **Five PIT-Safe Non-Kline Data Sources + TradFi 7x24 Shadow-Perp L2 Overnight Probe + Single-Venue Continuous 4h OI Backfill (`3.9% -> 90.9%`) + Live-Paper `meta_carry_4h` Parity + Dual-Domain Paper-vs-Backtest Drift Monitoring / 五大严格零前视非 K 线数据源全线贯通 + 币安 12 只美股永续 7×24 L2 隔夜探针 + 单所连续多年 OI 补齐与跨所拼接台阶根治 + 加密 `meta_carry_4h` 同源模拟盘实装与美股/加密双域每日漂移监控**：补齐正交双核右半边大脑并固化纯加密正交池隔离，扩容预注册先验假说库至 12 条（新增 `H_MS06` 影子永续探针与 `H_MS07` 宏观曲线全天候），上线 3 项只读定时同步任务与 2 条科研遥测端点，4 套全新离线 Phase V 回归测试全部通过。

### English Highlights (v0.34.0)
1. **Five PIT-Safe Non-Kline Data Pipelines & Single-Venue OI Continuity (`research_os/data_warehouse.py`, `altdata/pit_non_kline_sync.py`, `altdata/sec_8k_reader.py`, `research_os/tradfi_alt_factors.py`)**
   - **Single-Venue Continuous Historical OI Backfill**: Fixed the Binance 30-day `openInterestHist` truncation (`3.9%` coverage on 750-day 4h panels) with automatic multi-venue historical fallback (Bybit V5 / OKX) while strictly preferring a single-venue continuous series when the secondary venue covers the full span — eliminating artificial `2x–4x` cross-exchange OI step jumps inside OOS windows while enforcing `oi_ts <= bar_ts`.
   - **FRED Macro Yield-Curve & Credit Spreads (`macro_pit_series`)**: Added zero-key public FRED CSV ingestion (`DGS2`, `DGS10`, `BAMLH0A0HYM2`, `VIXCLS`) with mandatory `T+1` `available_date = obs_date + 1 day` enforcement to prevent intraday lookahead.
   - **SEC EDGAR PIT Filings (`sec_pit_filings`)**: Fixed default Fair Access `User-Agent` format and gzip response decoding; added strict `filed_date <= as_of_date` ingestion of material 8-K and Form 4 filings.
   - **TradFi 7×24 Shadow-Perp L2 Probe (`tradfi_shadow_perp_snapshots`)**: Added 15-minute read-only capture of Top-20 L2 orderbook imbalance (`l2_ofi_top20`), bid/ask depth, basis bps, funding rate, and OI across 12 Binance/OKX TradFi perpetuals (`SPY/QQQ/NVDA/TSLA/AAPL/COIN/MSTR/SOXL/SOXS/GLD/SNDK/ANT`) with exact US Eastern DST/EST session classification (`WEEKEND`, `PRE_MARKET`, `RTH`, `AFTER_HOURS`). Strictly enforces `policy="SHADOW_RTH_FOLLOWER_INFO_ONLY"` during regular US trading hours so shadow books never substitute for NYSE/NASDAQ L2, using non-RTH snapshots solely as read-only overnight/weekend crowding probes.
   - **Unified AltData Telemetry**: Exported `get_altdata_warehouse_summary()` aggregating OPRA days, shadow-perp snapshots, FRED 2s10s / HY OAS, SEC filings, and Crypto 4h/1h OI/Funding coverage.
2. **Institutional Engine Upgrade, Live Crypto `H_MS04` Parity & 12-Hypothesis Registry (`research_os/institutional_portfolio_engine.py`, `configs/hypothesis_registry.yaml`, `research_os/hypothesis_registry.py`)**
   - **100% Live-Paper Parity for Crypto `H_MS04` (`compute_live_crypto_meta_carry_weights`)**: Exposed an exact same-code real-time target weight solver reusing the backtest pipeline bit-for-bit (`max abs diff == 0.0`, fail-closed on insufficient data).
   - **Optional PIT Macro Risk-Parity Filter & Controlled OI Crowding Switch**: Upgraded `bridgewater_antonacci_allweather` to accept optional `macro_pit_series` (`available_ts <= bar_ts`, compressing equity risk cap to `0.60×` into `SHY/IEF/TLT/GLD` safe havens under `2s10s < -25 bps` or causal 90th-percentile `HY OAS > 4.5%`, bit-identical when `None`); kept 48-bar causal `oi_crowding_z` behind an explicit `use_oi_crowding=False` flag after clean 90.9% single-venue OI falsification showed small-sample feature overfitting when forced into the 3-feature meta-labeler.
   - **Pre-Registered Registry Expanded `10 -> 12`**: Preserved all 10 existing entries verbatim and added `H_MS06_TRADFI_SHADOW_PERP_L2_BASIS` (`DATA_BUILDING`, 60 trading days required) and `H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP` (`use_macro_pit=True`, `free_params=4`), with honest cumulative `n_trials_audit` accounting.
3. **Live-Paper `meta_carry_4h` Integration & Dual-Domain Paper-vs-Backtest Drift Monitor (`runtime_config.py`, `prism_core/alpha_x/crypto_runner.py`, `research_os/dual_paper_drift.py`)**
   - **Crypto `meta_carry_4h` Strategy Mode**: Added official `crypto_strategy_mode="meta_carry_4h"` executing 4h settlement-aligned long/short rebalancing through `FuturesRiskGuard` (ISOLATED + 30x/10x hard caps), `ConvexityExecutionFSM`, atomic `STOP_MARKET` protection, and `KILL_SWITCH` gates. Automatically excludes `tradfi_set` equity perpetuals when `symbols` is unset to preserve strict cross-market orthogonality ($\rho \approx 0.01$) against the US equity paper track.
   - **Dual-Domain Execution Drift Engine (`compute_dual_domain_paper_drift`)**: Reconciles US equity live paper holdings against same-day theoretical `allweather_hrp_dual_mom` weights (L1 weight drift, safe-haven gap, 90-day live gate progress) alongside Crypto `meta_carry_4h` fee/slippage/drawdown drift (`paper_only=True`, honest `WARMING_UP` when cold-started, zero heavy arrays leaked).
4. **Autopilot Jobs, Research OS APIs, UI Strip & Process Caching (`dashboard/{autopilot_orchestrator.py,routes_research_os.py,research_os.js}`, `research_os/service.py`)**
   - Registered 3 read-only Autopilot jobs (`tradfi_shadow_perp_l2_probe`, `tradfi_macro_sec_pit_sync`, `dual_domain_paper_drift_daily`; total `24` jobs), exposed `GET /api/research/altdata/status` and `GET /api/research/paper-drift/dual`, added a compact `+4.7 KB` bilingual AltData & Dual-Drift bar in `research_os.js` (total JS `1,733,612 B < 1,750,000 B`, `0` undefined i18n/CSS tokens), and added 90-second cache invalidation in `research_os/service.py` for cross-sectional/CTA queries.

### 中文核心更新亮点 (v0.34.0)
1. **五大严格零前视（PIT）非 K 线数据底座与跨所 OI 台阶根治（`data_warehouse.py`, `altdata/pit_non_kline_sync.py`, `sec_8k_reader.py`, `tradfi_alt_factors.py`）**
   - **加密多年连续 OI 补齐与单所同口径优先**：修复 Binance 历史 OI 仅限近 30 天（导致 750 天 4h 面板覆盖率仅 `3.9%`）的问题，自动回退 Bybit V5 / OKX 补齐多年历史并优先整段采用单一交易所同口径连续序列，彻底根除跨所拼接在 OOS 区间制造 `2×~4×` 虚假量纲台阶的隐患（本机实测 4h 真实 OI 覆盖率升至 **`90.93%`**），严格遵循 `oi_ts <= bar_ts`。
   - **FRED 免费宏观收益率曲线与信用利差（`macro_pit_series`）**：零密钥同步 `DGS2` / `DGS10` / `BAMLH0A0HYM2` / `VIXCLS` 多年历史，强制 `available_date = obs_date + 1 天` 防美东盘中偷看。
   - **SEC EDGAR 法定公告入库（`sec_pit_filings`）**：修复 SEC Fair Access 默认 `User-Agent` 被 403 拦截及 gzip 解压问题，按法定 `filed_date <= as_of_date` 严格入库重大 8-K 与 Form 4 公告。
   - **币安 12 只美股永续 7×24 L2 盘口隔夜探针（`tradfi_shadow_perp_snapshots`）**：每 15 分钟只读采集 12 只美股/黄金永续的 Top-20 盘口失衡（OFI）、深度、基差、资金费率与 OI 并精准区分美东 `WEEKEND / PRE_MARKET / RTH / AFTER_HOURS` 时段；美股常规盘（RTH）强制 `SHADOW_RTH_FOLLOWER_INFO_ONLY` 绝不误当正股 L2，仅非 RTH 休市/盘前窗口作为只读隔夜风险探针。
2. **机构引擎升级、加密 `H_MS04` 同源出口与 12 条先验假说库（`institutional_portfolio_engine.py`, `configs/hypothesis_registry.yaml`, `hypothesis_registry.py`）**
   - 新增 **`compute_live_crypto_meta_carry_weights()`** 与回测逐位同源（`max abs diff == 0.0`）；为美股全天候新增可选 `macro_pit_series` 宏观风险平价滤网（2s10s 深度倒挂或 HY 利差突破因果 90 分位时自动将股票预算压至 `0.60×` 并泊入 `SHY/IEF/TLT/GLD`）；将 48 期 OI 拥挤度特征设为显式开关 `use_oi_crowding=False`（保护既有 `H_MS04` 基准与生产模拟盘不被小样本过拟合特征静默污染）。
   - 严格保留既有 10 条假说记录不动，扩容至 **12 条**（新增 `H_MS06` 影子永续探针 `DATA_BUILDING` 与 `H_MS07` 宏观全天候），诚实累加全局 `n_trials_audit`。
3. **加密模拟盘同源实装 `meta_carry_4h`（含纯加密正交池隔离）与双域执行漂移监控（`runtime_config.py`, `crypto_runner.py`, `dual_paper_drift.py`）**
   - 正式支持 `crypto_strategy_mode="meta_carry_4h"`，按 4h 结算节拍运行并 100% 经过 `FuturesRiskGuard`（30x/10x 硬封顶）、`ConvexityExecutionFSM`、`STOP_MARKET` 保护单与 `KILL_SWITCH` 监控；默认模式下自动剔除 `tradfi_set` 美股永续，确保加密右侧与美股左侧保持跨市场零相关（$\rho \approx 0.01$）。
   - 新增跨市场双域 **`compute_dual_domain_paper_drift()`**，逐日对账美股全天候 L1 权重偏离、避风港占比落差与加密费用/滑点/回撤漂移（冷启动诚实标 `WARMING_UP`，强制 `paper_only=True`，0 重型数组泄漏）。
4. **Autopilot 定时任务、看板 API/监控条与研究服务缓存（`autopilot_orchestrator.py`, `routes_research_os.py`, `research_os.js`, `service.py`）**
   - 新增 3 项只读定时同步任务（总计 `24` 项）、上线 `GET /api/research/altdata/status` 与 `GET /api/research/paper-drift/dual`，并在研究台挂载紧凑双语「非 K 线 PIT 底座 & 双域漂移」监控条（总 JS `1,733,612 B < 1,750,000 B`，0 未定义 i18n/CSS 变量），同时为截面/CTA 服务增加 90s 进程内缓存及同步自动失效。

---

## [v0.33.0] — 2026-12-16 · `[Multi-Fund Institutional Quant Core: CSCV/PBO, HRP, Causal Orthogonalization, Meta-Labeling, All-Weather Dual-Mom & Multi-Pod Risk Parity · 集六大顶级私募量化内核 × 共同重叠期正交母组合 × 全天候避风港模拟盘实装]` · **Lumen OS 1.5**

> [!NOTE]
> **Multi-Fund Institutional Quant Research Suite (AQR / Man AHL / Winton / López de Prado / Two Sigma / WorldQuant / Bridgewater / Goldman QIS / Crypto Desk) + Automated Schwab OPRA Sync + Domain-Decoupled Friction & Scheduler + Zero-Trust Survivor Governance + `pquant up --all-markets` Supervisor Fix / 集六大顶级对冲基金中低频量化核心武器于一体 + 嘉信 OPRA 期权曲面自动日更回灌 + 美股/加密战场解耦与真实摩擦口径 + 10 大预注册假说库与零信任幸存者晋级桥 + 双市场守护进程防抢锁修复**：落地零逆矩阵 HRP 层次风险平价、带边界 Purge+Embargo 的 CSCV/PBO 回测过拟合概率、逐期因果截面正交化、严格因果 Meta-Labeling、Bridgewater×Antonacci 全天候避风港同源模拟盘策略及严格共同重叠期 Choueifaty-Coignard `DR >= 1.0` 正交双核母组合蓝图，新增 12 套离线对抗/零前视回归测试全部通过。

### English Highlights (v0.33.0)
1. **Multi-Fund Institutional Quant Math Core (`research_os/institutional_math.py`)**
   - **CSCV / PBO & CPCV (`compute_cscv_pbo_and_cpcv`)**: Full Bailey, Borwein, López de Prado & Zhu (2017) Combinatorial Symmetric Cross-Validation across all $\binom{S}{S/2}$ splits with strict boundary `purge_bars + embargo_bars` exclusion, mid-rank tie logits, OLS degradation slope, and transparent flat-plateau diagnostics (`variant_sharpe_spread`, `cpcv_all_paths_positive`, `plateau_flatness_note`) without altering the core PBO formula.
   - **Hierarchical Risk Parity (`compute_hrp_weights`)**: López de Prado (2016) zero-inversion HRP with adaptive $N/T$ diagonal shrinkage, suspended/zero-variance asset protection, Ward/Single hierarchical clustering, quasi-diagonalization, and exact box-constrained simplex projection.
   - **Two Sigma / WorldQuant Causal Cross-Sectional Orthogonalization (`causal_cross_sectional_orthogonalize`)**: Per-bar independent cross-sectional OLS residualization with zero cross-time leakage (reducing empirical 54-stock factor correlation from `0.2687` to `0.0000`).
   - **López de Prado Causal Meta-Labeling (`fit_predict_causal_meta_sizer`)**: Strictly causal secondary bet-sizing (`s <= t - horizon_bars - embargo_bars`, in-train standardization only, `bet_size ∈ [0.15, 1.0]`, never flipping primary direction).
2. **Institutional Portfolio Engine, All-Weather Safe-Haven & Overlap-Exact Multi-Pod Allocator (`research_os/institutional_portfolio_engine.py`, `research_os/multi_pod_service.py`)**
   - **4 Institutional Low-Parameter Presets (`free_params <= 4`)**: `aqr_man_hrp_vol_trend` (long-only multi-speed bell-curve trend × HRP × Moreira-Muir vol targeting × GP-2013), `twosigma_ortho_multi_alpha`, `lopez_meta_crypto_carry_trend`, and `bridgewater_antonacci_allweather` (automatic causal parking of idle risk budget into `SHY / IEF / TLT / GLD` safe havens under `<= 1.0` gross cap), all verified by future-mutation golden zero-lookahead tests (`max abs diff == 0.0`).
   - **Realistic Execution Fee Modes & 4-Gate Stress Testing**: Added `resolve_execution_fee_bps()` supporting `"taker"` (`1.5 / 5.0 bps`) and `"maker_mixed"` (`0.655 / 3.05 bps`, Post-Only + 35% chase parity) with mandatory `2.0×` friction stress testing (`6.10 bps` crypto), pure-OOS DSR, and 9-variant CSCV/PBO.
   - **Orthogonal Dual-Pod Blueprint & Choueifaty-Coignard `DR >= 1.0`**: Fixed multi-pod diversification ratio to compute exact PSD sample covariance over the common active overlap (`DR >= 1.0` guaranteed), added independent `overlap_only_audit` eliminating cross-market start-date skew, added `select_orthogonal_pods(max_corr=0.55)` collinear pruning, and exposed `GET /api/research/multi-pod/blueprint` (`paper_only=True`, `live_unlock_allowed=False`).
3. **Pre-Registered 10-Hypothesis Registry, EDFS Accounting & Zero-Trust Survivor Promotion (`configs/hypothesis_registry.yaml`, `research_os/hypothesis_registry.py`, `dashboard/{routes_research_os.py,research_os.js}`)**
   - Established a schema-enforced 10-hypothesis institutional registry (5 Goldman Sachs QIS + 5 multi-fund hypotheses across TradFi, Crypto 1h/4h, OPRA, and Prediction, all requiring explicit economic mechanism, counterparty, kill criteria, and `1 <= free_params <= 4`) with honest cumulative `n_trials_audit` accounting, idempotent `record_audit_to_edfs_ledger()`, and zero-trust server-recomputed Fail-Closed `POST /api/research/hypotheses/promote` (only verified `SURVIVED` entries can emit `paper_only=True`, `required_paper_days=90` shadow proposals).
   - Upgraded `research_os.js` with market-adaptive default fees, institutional lineage badges, `Maker-Mix` / `All-Weather` tags, Multi-Pod dispersion strip, and orthogonal dual-pod blueprint card (keeping total JS under `1,750,000 B` with `0` undefined i18n keys).
4. **Live-Paper Strategy Parity, Automated OPRA Sync, Domain-Decoupled Research & Supervisor Hardening**
   - **US Equities Live-Paper Strategy (`strategy/registry.py`, `engine/strategy_executors.py`, `risk/gate.py`)**: Registered pure-math `allweather_hrp_dual_mom` powered directly by `compute_live_allweather_hrp_target_weights()` (100% identical math between backtest and paper trading, `llm_required=False`, `SHY/IEF/TLT/GLD` safe-haven parking, preserving `KILL_SWITCH`, protective `SELL`, and 90-day live gates).
   - **Automated Schwab OPRA Daily Sync & Historical Backfill (`options/schwab_chain.py`, `dashboard/autopilot_orchestrator.py`)**: Added PIT-safe `backfill_options_snapshots_to_warehouse()` and registered `tradfi_opra_options_sync` (ET RTH collection, 3h dedup, graceful no-token skip, automatic EDFS `DATA_INGESTED` trigger).
   - **Domain-Decoupled Research & Market-Adaptive Friction (`ai_central_dispatcher.py`, `two_stage_sim.py`, `service.py`)**: Decoupled `market_mode="both"` to run `tradfi_50 × 1d` and `crypto_broad × 1h` with domain-filtered slow recipes; added `resolve_market_friction_defaults()` (US zero-commission `0.5/0.2 bps` + realistic spread/impact vs Crypto VIP0) and risk-preserving causal `min_hold_bars`.
   - **Supervisor & Release CI Fixes (`ops/init_supervisor.py`, `ops/supervisor.py`, `.github/workflows/release.yml`)**: Forced `--venue schwab/ibkr` for `paper` under `pquant up --all-markets` preventing lock contention with `crypto_paper`; recognized HTTP `401` admin-auth responses as live in `probe_http()`; automated `CHANGELOG.md` extraction into GitHub Release notes.

### 中文核心更新亮点 (v0.33.0)
1. **集六大顶级私募核心数学核于一体（`research_os/institutional_math.py`）**
   - **CSCV / PBO 回测过拟合概率与 CPCV 路径检验（`compute_cscv_pbo_and_cpcv`）**：实现 Bailey-Borwein-López de Prado-Zhu (2017) 全组合 $\binom{S}{S/2}$ 切分，所有训练/测试相邻块边界强制剔除 `purge_bars + embargo_bars` 过渡样本，输出精确 `pbo`、中位 OOS Sharpe、P5 尾部路径及平坦高原透明诊断（不改原 `pbo` 公式）。
   - **HRP 零逆矩阵层次风险平价（`compute_hrp_weights`）**：López de Prado (2016) 层次聚类 + 准对角化 + 递归二分逆方差分配，含随 `N/T` 自适应对角收缩、停牌零方差保护与盒约束精确单纯形投影。
   - **Two Sigma / WorldQuant 逐期因果截面正交化（`causal_cross_sectional_orthogonalize`）**：逐 bar 独立截面 OLS 残差剥离，零跨时间借用（美股 54 股实仓将因子平均相关性从 `0.2687` 精确归零至 `0.0000`）。
   - **López de Prado 因果 Meta-Labeling（`fit_predict_causal_meta_sizer`）**：严格锁定历史训练集 `s <= t - horizon_bars - embargo_bars` 与训练集内标准化，仅缩仓位 `bet_size ∈ [0.15, 1.0]` 永不翻转一阶方向。
2. **多机构组合回测引擎、全天候避风港与共同重叠期正交母组合（`institutional_portfolio_engine.py`、`multi_pod_service.py`）**
   - **4 套低自由度（`<= 4` 参数）跨机构预设**：内置 `aqr_man_hrp_vol_trend`、`twosigma_ortho_multi_alpha`、`lopez_meta_crypto_carry_trend` 及全新 **`bridgewater_antonacci_allweather`**（风险资产纯多头跨速钟形趋势 × HRP × 波动率目标，闲置预算自动因果泊入 `SHY / IEF / TLT / GLD` 避风港），全部通过未来篡改黄金零前视回归（`max abs diff == 0.0`）。
   - **真实执行摩擦口径与四重严审**：新增 `resolve_execution_fee_bps()` 支持 `"taker"` 与 `"maker_mixed"`（对齐 Post-Only + 35% 追价：加密 `3.05 bps` / 2× 压测 `6.10 bps`），统一执行 **80/20 盲测 + 跨频率纯 OOS DSR + 9 邻域 CSCV/PBO + 2× 摩擦压测**。
   - **正统 Choueifaty-Coignard `DR >= 1.0` 与去共线双核蓝图**：修复异步跨期补零导致的分散度失真，严格在全 Pod 共同重叠期计算半正定协方差 `DR >= 1.0` 与独立 `overlap_only_audit`（消除 10 年美股 + 2 年加密拼接 OOS 错位偏差）；新增 `select_orthogonal_pods(max_corr=0.55)` 自动剔除冗余共线 Pod，上线 `GET /api/research/multi-pod/blueprint`（强制 `paper_only=True, live_unlock_allowed=False`）。
3. **10 大跨机构预注册假说库、EDFS 试错记账与零信任影跑晋级桥（`configs/hypothesis_registry.yaml`、`hypothesis_registry.py`、`routes_research_os.py`、`research_os.js`）**
   - 预注册 10 条涵盖高盛 QIS / AQR / Man AHL / Bridgewater / Two Sigma / López de Prado / Crypto Desk 的结构性假说（强制经济学机理、对手盘、证伪红线与 `1 <= free_params <= 4`），诚实累加全局 `n_trials_audit`、支持 `record_audit_to_edfs_ledger()` 幂等记账至 EDFS 试验账本，并上线零信任服务端重算的 `POST /api/research/hypotheses/promote`（拒绝前端伪造 `SURVIVED`，仅真全绿过关才产出 `paper_only=True`, `required_paper_days=90` 影跑草案）。
   - 前端紧凑升级机构流派徽标、`Maker-Mix` / `All-Weather` 标签、Multi-Pod 分散栏与正交双核蓝图卡片（总 JS `1,728,820 B < 1,750,000 B`，`0` 未定义 i18n 键）。
4. **美股全天候模拟盘同源实装、OPRA 自动采集、域解耦与运维守护修复**
   - **美股模拟盘新主力策略 `allweather_hrp_dual_mom`**（`strategy/registry.py`、`strategy_executors.py`、`risk/gate.py`）：100% 同源复用 `compute_live_allweather_hrp_target_weights()`（`llm_required=False`，免受残留 `yellow` 黄灯误截半，保留 `KILL_SWITCH`、保护性 `SELL` 与 90 天实盘门禁）。
   - **嘉信 OPRA 期权曲面每日自动同步与历史回灌**（`options/schwab_chain.py`、`autopilot_orchestrator.py`）：新增 PIT 安全的 `backfill_options_snapshots_to_warehouse()`，注册 `tradfi_opra_options_sync` 美东盘中定时采集（3h 去重、无凭证优雅跳过、入库自动推 EDFS `DATA_INGESTED`）。
   - **战场解耦与美股零佣金摩擦口径**（`ai_central_dispatcher.py`、`two_stage_sim.py`、`service.py`）：`both` 模式解耦为 `tradfi_50 × 1d` 与 `crypto_broad × 1h` 并按域过滤专享配方；快速回测新增市场自适应摩擦（美股 `0.5/0.2 bps` + 真实点差/冲击滑点）与严守止损/熔断优先权的因果 `min_hold_bars`。
   - **守护进程防抢锁与自动化 Release 修复**（`ops/init_supervisor.py`、`ops/supervisor.py`、`.github/workflows/release.yml`）：`pquant up --all-markets` 下美股 `paper` 强制 `--venue schwab/ibkr` 根治与 `crypto_paper` 抢锁互杀；`probe_http()` 正确将本地管理员认证 `HTTP 401` 视为存活；发版工作流自动提取 `CHANGELOG.md` 写入 GitHub Release 正文。

---

## [v0.32.0] — 2026-12-16 · `[Dual-Layer Alpha & Schwab OPRA GEX Bridge, Research OS P0/P1 Fixes & Full-Repo 28-Item Red-Team Hardening · 双层解耦盈利架构 × 嘉信 OPRA 期权链路 × 全仓 28 项红队清零]` · **Lumen OS 1.5**

> [!NOTE]
> **Dual-Layer Alpha Decoupling + Free Schwab OPRA Options Surface Bridge + Research OS Full-Chain P0/P1 Fixes + Full-Repo 14 P0 / 14 P1 Red-Team Hardening / 双层解耦盈利架构 + 免费嘉信 OPRA 期权曲面落盘与消费 + Research OS 全链路数学/渲染修复 + 全仓 14 项 P0 / 14 项 P1 红队审计彻底清零**：将低换手慢变量（期权 GEX/Skew、Funding Carry、OI-Price 背离）与执行层快微结构（VPIN/OFI/Footprint，保护性止损永远零延迟直通）正式物理分层；打通 Schwab 免费 OPRA 期权链 GEX / Zero-Gamma Flip / 25D Skew / 左尾概率落盘 DuckDB 与风控消费；全面根治截面/因子/快速回测失真与 UI 圆角适配；并完成覆盖 EDFS 气隙防伪造、零未来函数与 PIT 因果性、美股降杠与月度调仓解死锁、加密真实漂移审计与穿损止损、六层风控中心救活的全仓 28 项红队加固，新增 7 套离线回归测试套件全量通过。

### English Highlights (v0.32.0)
1. **Dual-Layer Alpha Architecture & Free Schwab OPRA Options Surface Bridge**
   - **Schwab OPRA Live GEX / Tail / 25D Skew Pipeline** (`options/schwab_chain.py`, `research_os/tradfi_alt_factors.py`, `options/live_vol_signal.py`, `research_os/data_warehouse.py`): Added `compute_chain_gex_and_tail()` and atomic `summary.json` (`data_source="schwab_opra_live"`) persistence plus DuckDB `options_surface_snapshots` time-series storage (`upsert_options_surface_snapshot`, `query_options_surface_history`); upgraded `tradfi_alt_factors.py` to reconstruct missing summaries from `.parquet` snapshots and include `skew_25d` / `term_ratio_30_90` / `put_call_oi_ratio` in defensive scoring; wired `qqq_skew_25d >= 0.08` into `live_vol_signal.py` (`ELEVATED` + `BACKWARDATION` resonance scaling to `0.68×`).
   - **Execution-Layer L3 Microstructure Sinking & Slow Orthogonal Cross-Sectional Factors** (`research_os/cta_execution.py`, `prism_core/alpha_x/crypto_runner.py`, `research_os/cross_sectional.py`, `prism_core/alpha_x/carry_shadow_ledger.py`): Sunk fast L3 orderflow (`microstructure_context`: VPIN/OFI/Footprint) into `plan_cta_execution_slices()` with hard-capped `2.5×` toxic-flow buffer and strict Post-Only Footprint anchoring while guaranteeing zero-delay pass-through for protective stops; annotated cross-sectional factors with `horizon_tier` / `recommended_role` / `signal_half_life_bars` and added strictly causal slow factors `funding_carry_slow` & `oi_price_divergence_slow`; added `score_carry_opportunities()` and `build_carry_health_report()` to the Carry shadow ledger.
2. **Research OS Full-Chain P0/P1 Math, Warehouse & UI Fixes**
   - **Statistical & Backtest Integrity** (`research_os/{cross_sectional,factor_lab,ai_central_dispatcher,two_stage_sim,data_warehouse}.py`): Fixed tie-handling mid-ranks and zero-variance guards (`_rank_1d` / `_rankdata`); replaced double-compressed `factor_lab.py` effective-$N$ with Newey-West HAC; fixed `ai_central_dispatcher.py` `get_status()` → `get_snapshot()` silent crash and deduplicated idle `scheduled_autopilot` snapshots; eliminated Double Z-score distortion in `two_stage_sim.py` and switched crypto funding simulation to direction-sensitive real funding rates while preserving the P1-8 high-water-mark lock; corrected `$TNX` 10× scaling (`/ 1000.0`), true intraday `tradfi 4h` aggregation, and `maintain_warehouse()` stale-row purging.
   - **Research Console & Material You Polish** (`dashboard/{research_os.js,index.html,styles.css,routes_research_os.py}`): Synchronized the 2 slow factors (`8` cross-sectional factors total), restored `csmom_vol_adj` default, surfaced `#rosCsSummaryCard` with unified `26px`/`18px` Material You corner radius, auto-synced factor polarity, fixed shadow-bridge field mapping, and preserved explicit `0.0` numeric parameters.
3. **Full-Repo Red-Team Hardening (14 P0 + 14 P1 Resolved)**
   - **EDFS Air-Gap & Anti-Overfitting Gates** (`edfs/adapters.py`, `overfit_metrics.py`, `two_stage_sim.py`, `prediction/calibration_engine.py`): Extended L0 AST lookahead blocking to `bfill`, `pct_change(-k)`, `diff(-k)`, `np.roll(-k)`, and `rolling(center=True)`; enforced return-series recomputed moments, `L3_OBS_MISMATCH`, `periods_per_year ∈ [12, 525600]`, and `trials_sharpe_std >= 0.10` in L3 air-gap validation; zeroed negative/zero Sharpe plateau scores; bound `two_stage_sim.py` `passed_gate` strictly to `wf_passed` + pure OOS positive return/Sharpe with true skewness/kurtosis/`n_obs`; aligned `calibration_engine.py` DSR annualization and independent `cal_120s_sample`.
   - **Zero Lookahead, Strictly Causal PIT & Research Coupling** (`ai_central_dispatcher.py`, `cta_engine.py`, `orderflow_features.py`, `asymmetric_scheduler.py`, `factor_lab.py`, `data_warehouse.py`, `tradfi_alt_factors.py`, `shadow_paper_bridge.py`, `hmm_regime.py`, `cross_sectional.py`, `service.py`): Restricted Stage 5 HMM strictly to 80% IS causal fitting and blocked negative-OOS champion promotion; enforced pure-OOS DSR + per-fold Walk-Forward state resets, true stop-gap execution (no same-bar re-entry), and `_unlisted (c=0.0)` filtering in `cta_engine.py`; eliminated global `any()` backfill contamination in `orderflow_features.py`; strictly lagged intraday TradFi macro joins (`VIX`/`TNX`) to prior-day close; supported SEC Form 4 `dollar_value` + `as_of_date` PIT filtering; prevented `UNAUDITED` shadow parity from reporting `parity_clean=True` and cleared purge-boundary positions in `cross_sectional.py`.
   - **US Equities De-Leveraging Fidelity, Rebalance Unblock & Risk Gate** (`strategy/registry.py`, `engine/strategy_executors.py`, `risk/gate.py`, `strategy/dynamic_universe.py`, `strategy/lab_risk_overlay.py`): Preserved low-exposure defensive weights instead of renormalizing back to 100%; added in-universe overweight trim `SELL` orders to break 100% `SHY` monthly rebalance deadlocks; exempted non-LLM / `pure_math_cta` runs from stale `yellow` 50% halving; fixed long-only FIP polarity in `dynamic_universe.py`; blocked future-dated overlay snapshots (`age_days < 0`).
   - **Crypto Drift Audit Honesty, Stampede Sizing & Stop-Gap Realism** (`execution_fsm.py`, `paper_drift_audit.py`, `pure_math_cta_crypto.py`, `crypto_runner.py`): Executed gapped market stops at true breach price and persisted `notional_usd`/slippage/fee mode on `_close_full`; removed circular `0.0%` fee-drift math in `paper_drift_audit.py` (explicitly flagging `telemetry_complete` / `INSUFFICIENT_TELEMETRY`); converted `open_interest_usd` to true USD notional and preserved low gross exposure without `min_leverage` override; passed `funding_intervals_sec` on WS fast-path and rolled back failed live closes under lock with `pending_reconcile=True` fail-closed.
   - **6-Layer Risk Center Revival, K-Line Position Overlays & Carry Basis** (`dashboard/{risk_overview,autopilot_orchestrator,kline_service,routes_research_os}.py`, `dashboard/research_os.js`): Fixed 4 schema mismatches (`quantity`/`avg_price`/`daily_pnl`/`equity_usd`) restoring live position exposure, daily drawdown warning/halt lights, and crypto futures monitoring in the 6-Layer Risk Center; separated `index_price`/`mark_price` for real Carry basis drawdown and wired `edfs_scheduler` passthrough; aligned US K-line position & trailing-stop overlays and `w_carry`/`corr_cluster_threshold` shadow parameters.

### 中文核心更新亮点 (v0.32.0)
1. **双层解耦盈利架构 × 免费嘉信 OPRA 期权曲面链路**
   - **嘉信 OPRA 实时期权链 GEX / 25D Skew / 左尾概率落盘与消费**（`options/schwab_chain.py`、`research_os/tradfi_alt_factors.py`、`options/live_vol_signal.py`、`research_os/data_warehouse.py`）：新增 `compute_chain_gex_and_tail()` 与原子落盘 `summary.json`（`data_source="schwab_opra_live"`），DuckDB 新增 `options_surface_snapshots` 时序表与读写接口；`tradfi_alt_factors.py` 支持缺失 `summary.json` 时从 `.parquet` 离线回算并将 `skew_25d` / `term_ratio_30_90` / `put_call_oi_ratio` 纳入防御扣分；`live_vol_signal.py` 接入 `qqq_skew_25d >= 0.08` 触发 `ELEVATED` 并与 `BACKWARDATION` 共振收敛仓位乘数至 `0.68`。
   - **L3 快微结构下沉执行层 + 低换手正交慢因子**（`research_os/cta_execution.py`、`prism_core/alpha_x/crypto_runner.py`、`research_os/cross_sectional.py`、`prism_core/alpha_x/carry_shadow_ledger.py`）：`plan_cta_execution_slices()` 消费 `microstructure_context`（毒流外扩硬封顶 `2.5×` + Footprint 锚定严守 Post-Only，保护性止损永远零延迟直通）；横截面因子全面标注 `horizon_tier` / `recommended_role` / `signal_half_life_bars`，新增严格因果慢因子 `funding_carry_slow` 与 `oi_price_divergence_slow`；Carry 影子账本新增机会排序 `score_carry_opportunities()` 与健康报告 `build_carry_health_report()`。
2. **Research OS 全链路 P0/P1 数学、数据仓与前端修复**
   - **统计与仿真口径校准**（`research_os/{cross_sectional,factor_lab,ai_central_dispatcher,two_stage_sim,data_warehouse}.py`）：修复 `_rank_1d`/`_rankdata` 平局中位秩与零方差守卫；`factor_lab.py` 改用 Newey-West HAC 替代双重压缩；修复 `ai_central_dispatcher.py` `get_status()`→`get_snapshot()` 静默崩溃与 `scheduled_autopilot` 同快照空转；拆除 `two_stage_sim.py` Double Z-score 并改用方向敏感真实加密资金费率（100% 保留 P1-8 峰值不重置红线）；修正 `$TNX` 10× 量纲、美股 `4h` 真实盘中聚合及 `maintain_warehouse()` 脏行清洗。
   - **研究台前端联动与 Material You 圆角适配**（`dashboard/{research_os.js,index.html,styles.css,routes_research_os.py}`）：同步 2 个新慢因子（共 8 个截面因子）、默认因子切回 `csmom_vol_adj`、显示 `#rosCsSummaryCard` 并统一 `26px`/`18px` 大圆角、自动同步因子方向、修复影跑字段映射并保持 `0.0` 显式数值保真。
3. **全仓红队深度审计 14 项 P0 + 14 项 P1 彻底清零**
   - **防过拟合数学门禁与 EDFS 气隙加固**（`edfs/adapters.py`、`overfit_metrics.py`、`two_stage_sim.py`、`prediction/calibration_engine.py`）：L0 AST 补齐拦截 `bfill`/`pct_change(-k)`/`diff(-k)`/`np.roll(-k)`/`rolling(center=True)`；L3 气隙强制以 `returns` 实算矩优先，硬锁 `L3_OBS_MISMATCH`、`periods_per_year ∈ [12, 525600]` 与 `trials_sharpe_std >= 0.10`；负/零夏普高原分归 `0.0`；`two_stage_sim.py` `passed_gate` 强绑定 `wf_passed` 与纯 OOS 正收益/夏普并传入真实高阶矩与 `n_obs`；对齐 `calibration_engine.py` DSR 年化口径与独立 `cal_120s_sample`。
   - **零未来函数、严格 PIT 与 Research OS 耦合修复**（`ai_central_dispatcher.py`、`cta_engine.py`、`orderflow_features.py`、`asymmetric_scheduler.py`、`factor_lab.py`、`data_warehouse.py`、`tradfi_alt_factors.py`、`shadow_paper_bridge.py`、`hmm_regime.py`、`cross_sectional.py`、`service.py`）：Stage 5 HMM 严守 80% IS 因果拟合且禁止负 OOS 冠军登顶；`cta_engine.py` 改检纯 OOS DSR + 独立折边界重置 WF、ATR 跳空穿损按真实穿损价止损禁同柱重开、过滤 `_unlisted (c=0.0)` 并对齐实盘求解器；消除 `orderflow_features.py` 全局 `any()` 污染；美股盘中宏观（VIX/TNX）严格滞后前日收盘；SEC Form 4 兼容 `dollar_value` 与 `as_of_date` PIT 截断；`shadow_paper_bridge.py` 禁止 `UNAUDITED` 标 `parity_clean=True`；`cross_sectional.py` purge 断层清仓归零。
   - **美股降杠保真、月度调仓解死锁与风控门控**（`strategy/registry.py`、`engine/strategy_executors.py`、`risk/gate.py`、`strategy/dynamic_universe.py`、`strategy/lab_risk_overlay.py`）：保留低敞口防御降杠权重不再拉回 100% 满仓；新增在池超配减仓 `SELL` 解开 100% `SHY` 整月死锁；关闭 LLM / `pure_math_cta` 彻底忽略残留 `yellow` 灯截半；修正纯多头 FIP 符号不再奖励阴跌熊股；拦截未来快照 `age_days < 0`。
   - **加密真实漂移审计、防踩踏量纲与跳空/快路径保护**（`execution_fsm.py`、`paper_drift_audit.py`、`pure_math_cta_crypto.py`、`crypto_runner.py`）：跳空市价止损按真实穿损价成交，`_close_full` 落盘真实 `notional_usd`/滑点/费率模式；拆除反推恒等 `0.0%` 自欺审计并显式标记 `telemetry_complete` / `INSUFFICIENT_TELEMETRY`；`open_interest_usd` 严格换算美元名义额，低总敞口降杠不被归一/`min_leverage` 抹平；WS 快路径透传 `funding_intervals_sec` 且实盘平仓失败锁内回滚标 `pending_reconcile=True` fail-closed。
   - **六层风控中心救活、K 线持仓线与 Carry 真实基差**（`dashboard/{risk_overview,autopilot_orchestrator,kline_service,routes_research_os}.py`、`dashboard/research_os.js`）：兼容 `quantity`/`avg_price`/`daily_pnl`/`equity_usd` 彻底救活六层风控中心持仓暴露、当日回撤警戒/熔断灯与加密合约监控；Carry 区分 `index_price`/`mark_price` 还原真实基差并透传 `edfs_scheduler`；美股 K 线兼容 `avg_price` 与追踪止损线；补齐 `w_carry`/`corr_cluster_threshold` 与 `8 截面因子` 展示。

---

## [v0.31.5] — 2026-12-16 · `[Institutional Red-Team Security, EDFS AppContainer Air-Gap & Quant Math Hardening · 实盘执行安全 × EDFS 内核级气隙沙箱 × 量化数学 6 轮红队全清零]` · **Lumen OS 1.5**

> [!NOTE]
> **Full-Stack Red-Team Hardening Across Live Execution, EDFS Sandbox, Quant Math & Dashboard Auth / 实盘执行安全全面加固（FIX-1~6 + 全仓 P0/P1/P2 清零）+ EDFS 5 轮红队与 Windows AppContainer/Job Object 进程级气隙沙箱 + 高盛级量化数学核 6 轮反泄漏/反过拟合重构 + Dashboard 鉴权与 K 线修复**：在 `v0.31.0` 之后连续完成多轮深度红队审计与回归验证，彻底封堵美股/加密实盘急停、超时孤儿单、并发对账、30x 杠杆红线、EDFS 子线程气隙穿透、GP-2013/DSR/Newey-West/Walk-Forward/漂移换手数学漏洞及 Dashboard `/evidence` 鉴权与 K 线重采样问题，新增并加固 250+ 离线回归测试全部通过。

### English Highlights (v0.31.5)
1. **Live Execution Safety Hardening — Crypto 7 Perp Venues & US Equities (FIX-1 ~ FIX-6 + Round-3 & Full-Repo P0/P1/P2)**
   - **Crypto `KILL_SWITCH` Real Entry Cancellation & Protective `reduceOnly` Preservation** (`crypto_runner.py`, `venues/perps/{base,binance_perp,bybit_perp,okx_perp,alt_perps}.py`): Implemented real open-order listing (with full Bybit pagination), explicit `reduceOnly` classification, and retry-until-terminal cancellation across all 7 perpetual adapters (**Binance, Bybit, OKX, Bitget, GateIO, KuCoin, Hyperliquid**); fixed daemon `kill_cancelled_this_wait` and `eff_kill_path` propagation so `KILL_SWITCH` never silently exits with `cancelled_count=0` and never calls blanket `allOpenOrders` that would delete protective stops.
   - **Deterministic `client_order_id`, Timeout/Rollback Order Reconciliation & 30x Hard Leverage Gate** (`crypto_runner.py`, `execution_fsm.py`, `futures_risk_guard.py`, `binance_perp.py`, `bybit_perp.py`, `okx_perp.py`): Persisted write-ahead crypto order intents with deterministic `client_order_id` (`-5022` `_R1` retry continuity); required order-status verification (`NOT_FOUND` is never treated as terminal proof) and owned-entry-only cancellation before rollback without touching manual orders; hardened Binance stop-loss failure rollback with pre-entry position baseline delta capping (never wiping existing same-side positions or misfiring `-2022`); enforced the **30x absolute leverage cap** across both `evaluate_entry` and `CryptoLiveGate.check` (even under `allow_high_leverage_sandbox=True`) and aligned FSM position size/margin with guard `effective_leverage` (including TradFi 10x / off-hours 3x caps).
   - **Multi-Venue Reconcile Parity, Fail-Closed Lock & Omni-Scanner 451 Fallback** (`live_reconcile.py`, `execution_fsm.py`, `crypto_runner.py`, `alt_perps.py`, `okx_perp.py`, `omni_scanner.py`): Required `status in {"ready", "ok"}` in `live_reconcile` so transient network/auth failures degrade safely without false `KILL_SWITCH`; unified `"quantity"` across all 4 `alt_perps` adapters and converted OKX contract counts via `ct_val` to base coin quantity; added Bitget `reduce_position()` and isolated margin locking; protected `pending_reconcile` placeholder positions from premature flattening; enforced fail-closed timeout on `alpha_x_state_lock`, isolated degraded live cycles from polluting the `paper` ledger, and added hardened TLS + URL-encoded automatic OKX fallback on Binance HTTP 451 geo-blocks (`omni_scanner.py`).
   - **US Equities `LiveBroker`, 4 Broker Clients, `TradingRunner` & Terminal Ledger Unification** (`live_broker.py`, `schwab_client.py`, `runner.py`, `trading_terminal/service.py`, `routes_trading_terminal.py`, `venues/{alpaca,ibkr,tradier,schwab,bitget,gateio,kucoin}_client.py`):
     - Added fsync write-ahead order intents (`PREPARED`/`SUBMITTING`/`UNKNOWN`) and native `client_order_id` propagation across Alpaca, IBKR, Tradier, Bitget, GateIO, and KuCoin (with local write-ahead + order reconciliation for Schwab, sorting missing `enteredTime` last); `_save()` `OSError` now immediately locks both in-memory and on-disk state.
     - Hardened `LiveBroker.sync()`: prohibited upgrading `WORKING`/unknown orders to terminal after 15s; added monotonic `_mutation_seq` and `_inflight_intent_ids` concurrency protection so slow lock-free snapshots cannot false-block or double-count `orders_by_day`; released state lock around cancel I/O; stopped native `get_order_by_client_id() -> None` from falling through to fuzzy manual-order adoption; reconciled strictly on confirmed `filled` quantity (blocking `CANCELED, filled=0` ghost-position washouts) with 30s lag grace measured from `fill_detected_at`; exempted protective `SELL` exits from `BUY`-induced symbol blocks.
     - Hardened `TradingRunner`: re-reads `KILL_SWITCH` at the final pre-submit layer before every `BUY`, runs an independent `≤ 1s` kill-monitor thread merging local pending/`INTENT:` snapshots with post-clean backoff to prevent 429 storms, and skips `INTENT:` placeholders in `_reconcile_stale_open_orders`.
     - Unified manual live terminal orders through `LiveBroker` sharing `live_ledger.json` with strict HTTP 400 validation, and added `GET /api/terminal/klines`.
2. **EDFS Air-Gap Security & Windows AppContainer / Job Object Sandbox (5+ Red-Team Rounds)**
   - **Process-Wide Unremovable Air-Gap Guard** (`edfs/models.py`): Added `ctx_lock`, irreversible process-level `permanent_ctx`, and `active_guard_ctxs` so child threads spawned during evaluation can never bypass `_audit_hook` or `_guarded_duckdb_connect`; preserved locked in-memory `_SafeDuckDBConnection` lifetime in `_guarded_sql`.
   - **OS-Level Windows AppContainer + Job Object & Cross-Platform POSIX Subprocess Isolation** (`edfs/sandbox.py`): Built isolated subprocess execution with strict JSON-only parent-child protocol (zero `pickle` deserialization, zero parent touch of untrusted evaluators/params, anti-forged `passed` without DSR), Windows AppContainer low-privilege SID isolation + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` grandchild termination on Windows and isolated process-group (`start_new_session` / `os.killpg`) read-only snapshot execution on Linux/macOS, Base64 bootstrap encoding (immune to single-quote paths like `O'Brien`), leak-free cleanup of all 6 Win32 pipe handles on error paths, `0.5s` shutdown watchdog in `close()`, and `_L3_RAW_ALLOWED_KEYS` support for `market` / `periods_per_year`.
   - **Fail-Closed Breakers, Lineage, Ledger & Verified Dataset Hardening** (`edfs/{breakers,funnel,ledger,adapters,scheduler}.py`): Immediate `breakers.trip()` on `HoldoutAirGapError` / `SandboxProtocolError`, atomic concurrent error counters & daily L1/token hard caps, corrupt-state/stale-instance protection, duplicate `trial_id` replay/mid-flight concurrency defense, `os._exit` hard-crash `effective_N` preservation without double counting, `VerifiedDataset` I/O binding, unused helper AST pruning & multi-hop `frozen` bypass prevention, DuckDB raw-connection/cursor/secret-parquet blocking, and `pit_guard` cache invalidation on CSV/Parquet/glob changes.
3. **Institutional Quant Math & Backtest Causality Hardening (6 Red-Team Rounds)**
   - **Exact Gârleanu & Pedersen (2013) Closed-Form & Live Parity** (`gp_rebalancer.py`, `cross_sectional.py`, `cta_engine.py`): Corrected Eq.(22) aim decay discount to exact $w_{\text{aim}} = 1/(1+\phi a)$ (removing arbitrary `floor=0.25` and `1e8` sentinel), stabilized Riccati solving across $\kappa \in [0, 10^{308}]$ without overflow or `0.05` clipping, aligned `gp_comparison` to an equal-exposure parity benchmark, and wired closed-form `step_gp_weights` recursion directly into `latest_live_allocation` with backtest volatility-scaling parity.
   - **Zero Lookahead, PIT Universe & Strictly Causal HMM** (`cross_sectional.py`, `cta_engine.py`, `two_stage_sim.py`, `hmm_regime.py`, `pit_guard.py`): Eliminated pre-listing future price backfill (`bfill`), same-close lookahead, open-execution current-bar leakage, and tail funding-interval backfill; enforced future-invariant PIT delisting & quantile counts; restricted HMM anchor selection strictly to in-sample `[:oos_split]` coverage with provenance verification; normalized `datetime`/`pd.Timestamp` before `date` comparison in `pit_guard.py`; enforced causal `ffill` on post-listing NaN gaps and deterministic cooldown recovery in `cta_engine.py`.
   - **Statistical Rigor, Mark-to-Market Drift Turnover & Solvency Guards** (`overfit_metrics.py`, `cross_sectional.py`, `two_stage_sim.py`, `crypto_cta_experiments.py`, `ai_central_dispatcher.py`): Scaled DSR `sigma_sr_d = sr_std_ann / sqrt(eff_ppy)` consistently across all frequencies and routed un-downsampled pure 20% OOS per-bar returns + `market`/`periods_per_year` into Crypto EDFS L3; removed Newey-West `n//3` truncation and `0.5*gamma0` floor (exposing `is_t_valid`/`oos_t_valid`); canonicalized all market aliases (`canonicalize_market`), fixed non-integer TradFi bars-per-day / sparse regime Sharpe / Sortino sign consistency; accounted for mark-to-market drifted weights on both regular and chase fills, terminal/forced-liquidation fees, bankruptcy halt (preventing `1e-6` floor leverage explosion), exit-bar PnL, per-fold hysteresis reset in nested Walk-Forward, and full-prefix `cum_ic` sampling.
4. **Dashboard Auth, K-Line Resampling & Prediction Lab Fixes**
   - **Admin Auth for `/evidence`** (`dashboard/server.py`): Protected `/evidence` and `/evidence/` behind local admin login (`401 ADMIN_AUTH_REQUIRED` when unauthenticated).
   - **TradFi `4h` Resampling, `30m` Support & HMM Market Calendar** (`dashboard/kline_service.py`, `research_os/service.py`): Added true `resample_bars(..., "4h")` on Yahoo primary/fallback paths, formal `"30m"` interval support, and market-aware HMM regime overlay caching.
   - **Prediction Lab Horizon Normalization** (`dashboard/routes_prediction_lab.py`): Mapped `route_a_events` and default fallback cleanly to `near_60d`.

### 中文核心更新亮点 (v0.31.5)
1. **实盘执行安全全面加固（FIX-1 ~ FIX-6 + Round-3 & 全仓红队 P0/P1/P2 清零）**
   - **加密 7 家永续适配器 `KILL_SWITCH` 真正撤开仓单与保护单严守**（`crypto_runner.py`、`venues/perps/*`）：为 **Binance、Bybit、OKX、Bitget、GateIO、KuCoin、Hyperliquid** 全面补齐开放挂单查询（Bybit 全量分页）、显式 `reduceOnly` 分类识别与急停持续重试撤开仓单；修复守护进程 `kill_cancelled_this_wait` 与 `eff_kill_path` 透传，杜绝静默返回 `cancelled_count=0`，严禁调用会误删保护性止损单的全撤接口。
   - **确定性 `client_order_id`、超时孤儿单对账与 30x 杠杆绝对红线**（`crypto_runner.py`、`execution_fsm.py`、`futures_risk_guard.py`、`binance_perp.py`、`bybit_perp.py`、`okx_perp.py`）：下单前持久化订单意图并全链路透传 `client_order_id`（含 Binance `-5022` `_R1` 重挂追踪）；异常/超时回滚前强制查单核验（`NOT_FOUND` 永不视作终态证明），仅撤本系统开仓单绝不误伤手工单；加固 Binance 止损失败回滚（开仓前采样持仓基线，按同向净增量且不超过委托量减仓，绝不误清老仓）；在 `evaluate_entry` 与 `CryptoLiveGate.check` 最终闸门硬性封死 **30x 上限**（`sandbox=True` 亦不得突破），并强制将 FSM 仓位与保证金对齐 `effective_leverage`（含 TradFi 10x / 非盘中 3x）。
   - **多所对账单位对齐、状态锁 Fail-Closed 与 451 地域限流自愈**（`live_reconcile.py`、`alt_perps.py`、`okx_perp.py`、`execution_fsm.py`、`omni_scanner.py`）：`live_reconcile` 强校验 `status in {"ready", "ok"}` 防断网/鉴权错误误写 `KILL_SWITCH`；4 家 `alt_perps` 统一输出 `"quantity"`，OKX 按 `ct_val` 折算标的币数；Bitget 补齐 `reduce_position()` 与逐仓模式锁定；`update_positions()` 跳过 `pending_reconcile` 占位仓且周期初先对账；`alpha_x_state_lock` 超时改为 Fail-Closed；实盘降级严禁污染 `paper` 账本；`omni_scanner` 新增 Binance HTTP 451 地域限制自动安全降级 OKX（带 URL 编码与硬校 TLS）。
   - **美股 `LiveBroker`、4 大券商适配器、`TradingRunner` 与交易终端账本统一**（`live_broker.py`、`schwab_client.py`、`runner.py`、`trading_terminal/service.py`、`routes_trading_terminal.py`、`venues/*_client.py`）：
     - 提交前 `fsync` 预写订单意图（`PREPARED`/`SUBMITTING`/`UNKNOWN`）并向 Alpaca/IBKR/Tradier/Bitget/GateIO/KuCoin 透传原生 `client_order_id`（Schwab 采用本地预写 + 查单对账，缺 `enteredTime` 排最后）；`_save()` `OSError` 立即同时封停内存与落盘状态。
     - 加固 `LiveBroker.sync()`：严禁超过 15 秒将 `WORKING`/未知状态升级为终态；引入单调 `_mutation_seq` 与 `_inflight_intent_ids` 并发世代保护，防止慢快照覆写误 `_block()` 或重复计数 `orders_by_day`；撤单 I/O 期间释放状态锁防死锁；原生 `get_order_by_client_id` 返回 `None` 时直接判未找到，禁止模糊误认领手工单；严格按确认 `filled` 结算（杜绝 `CANCELED, filled=0` 洗白外部幽灵仓），30s 延迟宽限改按首次观测成交时刻 `fill_detected_at` 起算；`blocked_symbols()` 放行保护性 `SELL` 止损出场。
     - 加固 `TradingRunner`：任何 `BUY` 提交前在最终责任层重新读取 `KILL_SWITCH`；新增独立 `≤ 1s` 急停监控线程（合并本地未决/`INTENT:` 快照，确认清空后自动退避防 429 轰炸）；`_reconcile_stale_open_orders` 跳过 `INTENT:` 占位单。
     - 交易终端新增 `GET /api/terminal/klines`，手动实盘统一经 `LiveBroker` 写入共享 `live_ledger.json` 并补齐参数校验（非法数量/限价返回 HTTP 400）。
2. **EDFS 气隙防泄密沙箱与 Windows AppContainer / Job Object 内核隔离（5+ 轮红队攻防）**
   - **进程级不可清除气隙围栏**（`edfs/models.py`）：新增 `ctx_lock`、进程级不可清除 `permanent_ctx` 与 `active_guard_ctxs`，彻底堵死评测期间派生子线程绕过 `_audit_hook` 与 `_guarded_duckdb_connect`；修复 `_guarded_sql` 过早关闭受控内存连接的问题。
   - **OS 级 Windows AppContainer + Job Object 与跨平台 POSIX 隔离进程沙箱**（`edfs/sandbox.py`）：落地独立子进程严格 JSON 协议（零 `pickle` 反序列化、父进程绝不触碰不可信评测器与参数、杜绝绕过 DSR 伪造 `passed`），Windows 下启用 AppContainer 低权限隔离 + Win32 Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 杜绝孙进程残留），Linux/macOS 下启用独立进程组（`start_new_session` / `os.killpg`）与只读快照隔离；支持 Base64 引导参数防单引号路径（如 `O'Brien`）截断、失败路径 6 个 Win32 管道句柄零泄漏释放、`close()` 0.5s 关机看门狗，以及 `_L3_RAW_ALLOWED_KEYS` 增补 `market`/`periods_per_year`。
   - **熔断器、血统指纹、账本与已验数据集全链路防绕过**（`edfs/{breakers,funnel,ledger,adapters,scheduler}.py`）：捕获 `HoldoutAirGapError` / `SandboxProtocolError` 立即 `breakers.trip()`；修复并发原子错误计数、每日 L1/Token 硬预算即时熔断、损坏状态与过时实例保护、重复 `trial_id` 重放/在途并发拦截、`os._exit` 硬崩溃保 `effective_N` 不丢不重、`VerifiedDataset` 路径强绑定、未使用顶层函数 AST 裁剪与多跳 `frozen` 绕过拦截、DuckDB 禁裸连接/游标/未授权 Parquet 读取，以及 `pit_guard` 缓存随文件/glob 变化自动失效。
3. **高盛级量化数学核与回测因果性 6 轮红队深度重构**
   - **Gârleanu & Pedersen (2013) 精确闭式解与实盘同构**（`gp_rebalancer.py`、`cross_sectional.py`、`cta_engine.py`）：修正 Eq.(22) 瞄准点折扣为精确 $w_{\text{aim}} = 1/(1+\phi a)$（移除 `floor=0.25` 与 `1e8` 哨兵）；实现 $\kappa \in [0, 10^{308}]$ 全域数值稳定 Riccati 求解（无溢出、无 NaN、无 `0.05` 截断）；`gp_comparison` 采用同目标敞口 parity 基准消灭虚假去杠杆省换手；实时目标 `latest_live_allocation` 真实执行 `step_gp_weights` 闭式递推并与回测波动率缩放一致。
   - **严守零前视泄漏、PIT 标的池与因果 HMM**（`cross_sectional.py`、`cta_engine.py`、`two_stage_sim.py`、`hmm_regime.py`、`pit_guard.py`）：消除上市前未来价格回填（`bfill`）、同根收盘价前视、开盘执行当根 bar 泄漏与尾根资金费率回填；保证 PIT 退市与分位数计数对未来上市完全不变；HMM anchor 严格按样本内 `[:oos_split]` 覆盖率选择并校验预计算来源指纹；`pit_guard.py` 先将 `datetime`/`pd.Timestamp` 转为 `.date()` 再比较；`cta_engine.py` 上市后缺口改严格因果 `ffill` 并修复回撤恢复死分支。
   - **统计检验严密化、逐期漂移换手与破产防线**（`overfit_metrics.py`、`cross_sectional.py`、`two_stage_sim.py`、`crypto_cta_experiments.py`、`ai_central_dispatcher.py`）：`overfit_metrics.py` 跨频率统一缩放 DSR `sigma_sr_d = sr_std_ann / sqrt(eff_ppy)`，Crypto EDFS L3 传入纯 20% OOS 未降采样逐期收益与真实年化周期；移除 Newey-West `n//3` 截断与 `0.5*gamma0` 虚假地板并向调度台透出 `is_t_valid`/`oos_t_valid`；全路径统一 `canonicalize_market`，修复美股非整数日 bar、稀疏体制夏普与 Sortino 符号一致性；常规与追价路径统一按逐期市值漂移权重计算换手与终期/非破产强平费用，破产即停杜绝 `1e-6` 地板杠杆爆炸，计入平仓 bar 损益，嵌套 Walk-Forward 每折独立重置滞回仓位，`rolling_cs_ic["cum_ic"]` 改为全量前缀和抽样。
4. **Dashboard 鉴权、K 线重采样与预测市场修复**
   - **`/evidence` 本地管理员登录保护**（`dashboard/server.py`）：开启本地管理员认证时，未登录访问 `/evidence` 与 `/evidence/` 统一返回 `401 ADMIN_AUTH_REQUIRED`。
   - **美股 `4h` 重采样、`30m` 支持与 HMM 日历对齐**（`dashboard/kline_service.py`、`research_os/service.py`）：TradFi `4h` Yahoo 主路径与热回退执行真实 `resample_bars(..., "4h")`（14400s 蜡烛），正式支持 `"30m"` 周期，HMM 体制覆盖透传真实 `market` 日历与缓存隔离。
   - **预测市场周期映射修复**（`dashboard/routes_prediction_lab.py`）：规范化 `route_a_events` 与默认回退至 `near_60d`。

---

## [v0.31.0] — 2026-12-13 · `[Top-Journal Quant Kernels & Autonomous LLM Research Loop · 顶刊数学内核 × 真·LLM 自主科研双闭环]` · **Lumen OS 1.5**

> [!NOTE]
> **Gârleanu & Pedersen (2013) Dynamic Rebalancing + Man AHL (2015) Bell-Curve Response + True Dual-Loop LLM Research + Critical Simulator & UX Fixes / 两大顶级量化论文闭式数学内核落地 + 真·LLM 自主造因子与跨轮受控实验双闭环 + 快速回测永死锁/巨鲸滑点核弹 Bug 根治 + 自研液态毛玻璃日期选择器**：将 *Journal of Finance* 动态降换手最优调仓与 Man AHL 非单调防过热响应函数写入核心引擎；打通 Stage 4 真·LLM 现场生成 AST 候选因子与 Stage 7 实验单反哺下一轮 Stage 6 赛马闭环；彻底根治快速回测 `-12%` 永久死锁、1.5 亿美元巨鲸冲击误算、50 股机构宽池 3 秒弹回与美股 `1h` 假深度告警，并上线自研 22px 液态毛玻璃大圆角日期选择器与影子盘反向衰减哨兵。

### English Highlights (v0.31.0)
1. **Top-Journal Closed-Form Quant Kernels (M1 & M2)**
   - **Gârleanu & Pedersen (2013, *Journal of Finance*) Dynamic Optimal Rebalancing** (`gp_rebalancer.py`, `cross_sectional.py`, `cta_engine.py`): Implemented strict 80% IS-only AR(1) factor decay estimation (`estimate_is_ar1_decay`), closed-form optimal trading rate $\alpha = \frac{-1+\sqrt{1+4\kappa}}{2\kappa}$, aim-portfolio decay discounting $w^{\text{aim}} = \frac{1}{1+\phi/a}$, and smooth partial rebalancing (`rebalance_mode="gp_dynamic"`), plus paired same-window `gp_comparison` A/B telemetry.
   - **Man AHL (Baz et al., 2015) Bell-Curve Anti-Overheat Response** (`cta_engine.py`): Added non-monotonic response $u(z) = z e^{-z^2/4}/0.89$ peaking at $|z|=\sqrt{2}$ and actively de-risking overextended blow-off regimes (`trend_response_mode="man_ahl_bell"`), paired with strictly causal double volatility normalization.
   - **Real Local Warehouse Verification**: On 182-day Binance 1h perpetuals (4,380 bars), `gp_dynamic` lifted full-period CTA net return from `-4.05%` to `+3.44%`, boosted 20% OOS Sharpe to `+2.99`, cut MaxDD to `4.04%`, and reduced turnover by `56.9%`. On 10-year 54-stock US Schwab daily bars (`tradfi_50 1d`), `GP-2013 + Man AHL` delivered `+42.81%` (`Sharpe +1.04`, `MaxDD 5.52%`).
2. **True Autonomous Dual-Loop LLM Research Engine**
   - **Loop ① — Stage 4 Live LLM AST Factor Mining** (`llm_analyst.py`, `ai_central_dispatcher.py`): Added `propose_llm_factor_blueprints()` feeding market, HMM regime, and pruned-factor failure context to the configured LLM to synthesize novel AST factor formulas, enforced by a 48-bar AST sandbox probe (blocking code injection, illegal operators, and crypto derivative fields on US equities) before entering pure-math PSI / correlation / 80% IS falsification.
   - **Loop ② — Stage 7 → Next-Round Stage 6 Directed Experiments**: Added `sanitize_llm_experiment_directive()` hard-bounds clamping so structured LLM experiment directives queue into `pending_llm_experiment` and compete fairly in the next round's Stage 6 80/20 race under uniform DSR trial accounting. Promoted `gp2013_dynamic_cta` and `gp2013_man_ahl_cta` into `_CTA_RECIPES`.
3. **Critical Backtest Engine & Research Workbench Fixes**
   - **Fixed Two-Stage Simulator `-12%` Permanent Deadlock & Whale-Impact Bug** (`two_stage_sim.py`): Replaced the permanent drawdown halt lock with a realistic cooldown-and-reset recovery mechanism; capped simulated retail order notional (`$5k–$25k`) and daily chase slippage, and exposed `total_cost_pct` / `cost_drag_pct` summary telemetry (eliminating the `0.00%` friction display bug).
   - **Fixed `tradfi_50` / `crypto_broad` 3-Second Snap-Back Bug** (`research_os.js`): Protected user-selected broad pools against 3-second global polling re-entry (`initResearchOs`) and eliminated redundant tab re-runs.
   - **Fixed Market-Calendar Warehouse Depth Thresholds** (`data_warehouse.py`): Calibrated recommended bar counts by `(market, interval)` (`tradfi: 1h=900, 4h=360, 1d=250`; `crypto: 1h=1500, 4h=500, 1d=300`) so 259-day US 1h datasets no longer trigger false 1,500-bar warnings.
4. **Liquid Glass Custom Date Picker, Telemetry Surfacing & P2 Hardening (M3 & M4)**
   - **Custom Material You × Liquid Glass Date Picker** (`research_os.js`, `styles.css`): Replaced native `<input type="date">` with a self-authored 22px frosted-glass calendar popover featuring year/month matrix jump, range highlighting, out-of-warehouse date disabling, and one-click Earliest / Latest / Clear pills.
   - **Mid-Low Frequency Defaults & Institutional Telemetry**: Upgraded Research OS defaults to `1h · 6,000 bars · residual_momentum · Sharpe-Mom` with `GP-2013 + Man AHL` enabled on CTA; surfaced Gross/Net returns, turnover, GP-2013 delta, OI/ETF guards, `data_snapshot_id` integrity badge, LLM rule-downgrade lock, and `stage_warnings`.
   - **Shadow Paper Live Alpha Decay Sentinel & DuckDB Resilience** (`shadow_paper_bridge.py`, `data_warehouse.py`, `ai_central_dispatcher.py`): Added `evaluate_live_alpha_decay()` (`DECAY_DEMOTE` auto-blocking live promotion on `>2×` slippage drift, `>8%` drawdown, or sustained negative alpha), modularized `_run_stage1_warehouse`, added `_connect()` retry backoff, and added 9 property/safety tests in `test_paper_quant_kernels.py`.

### 中文核心更新亮点 (v0.31.0)
1. **两大世界顶刊闭式量化数学内核落地（M1 & M2）**
   - **Gârleanu & Pedersen (2013, *Journal of Finance*) 动态降换手调仓器**（`gp_rebalancer.py`、`cross_sectional.py`、`cta_engine.py`）：实现严格 80% 样本内 AR(1) 衰减率估计（零 OOS 偷看）、闭式最优交易速率 $\alpha$、多期瞄准点衰减折扣 $w^{\text{aim}}$ 与平滑部分调仓（`rebalance_mode="gp_dynamic"`），并在横截面引擎同步输出同窗配对 `gp_comparison` A/B 对比。
   - **Man AHL (2015) 钟形防过热响应函数 + 双重因果波动率归一化**（`cta_engine.py`）：实现非单调响应函数 $u(z) = z e^{-z^2/4}/0.89$（$|z|=\sqrt{2}$ 达峰、极端插针过热区主动减仓，`trend_response_mode="man_ahl_bell"`）。
   - **本机真实数据实测验证**：加密 `1h` 4,380 根纯币安永续 CTA 经 `GP-2013` 后全段净收益由 `-4.05%` 扭亏至 **`+3.44%`**、20% 盲测 OOS 夏普跃升至 **`+2.99`**、MaxDD 压至 **`4.04%`**、换手直降 **56.9%**；10 年 54 股美股纯嘉信宽池（`tradfi_50 1d`）`GP-2013 + Man AHL` 达 **`+42.81%` · 夏普 `+1.04` · MaxDD `5.52%`**。
2. **真·LLM 大模型调度台「双自主科研闭环」**
   - **闭环 ① · Stage 4 真·LLM 现场造 AST 候选因子**（`llm_analyst.py`、`ai_central_dispatcher.py`）：新增 `propose_llm_factor_blueprints()`，结合当前市场、HMM 体制与淘汰因子死因现场生成新 AST 公式，经 48-bar 安全探针拦截代码注入/非法算子/美股禁用衍生品字段后送入纯数学 PSI + 相关性去重 + 80% IS 验毒机冷酷筛选。
   - **闭环 ② · Stage 7 审稿建议反哺下一轮 Stage 6 公平赛马**：新增 `sanitize_llm_experiment_directive()` 硬边界钳制，自动排队至下一轮 `pending_llm_experiment` 参与公平 80/20 赛马与统一 DSR 试错计数，并将 `gp2013_dynamic_cta` 与 `gp2013_man_ahl_cta` 置顶加入原生进化池。
3. **关键引擎与研究台核弹 Bug 根治**
   - **修复两阶段快速回测 `-12%` 永久死锁与 1.5 亿美元巨鲸滑点误算**（`two_stage_sim.py`）：改用机构级冷却期重启机制、按真实中小资金单笔规模（`$5k–$25k`）与日线追价封顶核算冲击滑点，并补齐 `total_cost_pct` / `cost_drag_pct` 汇总显示（消灭 `总摩擦成本 0.00%` 显示错位）。
   - **修复美股 50 股机构宽池 / 加密 36 合约池 3 秒弹回 12 标的池恶性 Bug**（`research_os.js`）：保护同域宽池免被全局 3 秒轮询重入覆盖并消除冗余重跑闪烁。
   - **修复美股 `1h` 假深度告警**（`data_warehouse.py`）：按市场交易日历与周期分级设定推荐门槛（美股 `1h=900 / 4h=360 / 1d=250`）。
4. **自研液态毛玻璃大圆角日期选择器、机构级遥测透出与 P2 稳健性加固（M3 & M4）**
   - **彻底干掉原生直角 `<input type="date">`**（`research_os.js`、`styles.css`）：上线自研 22px 液态毛玻璃日期选择器（年/月胶囊矩阵秒切、区间高亮、仓外日期置灰禁选、一键「仓内最早 / 仓内最新 / 清空」）。
   - **中低频默认体验与全指标透出**：默认开屏升级为 `1h · 6,000 根 · 残差动量 · 波动率调节动量`，CTA 默认启用 `GP-2013 + Man AHL`；透出毛/净双口径、纯多头超额、GP 降换手对比、OI/ETF 护栏、数据仓纯净度指纹、LLM 规则降级红章与 `stage_warnings`。
   - **影子盘反向 Alpha 衰减哨兵与底座加固**（`shadow_paper_bridge.py`、`data_warehouse.py`、`ai_central_dispatcher.py`）：新增 `evaluate_live_alpha_decay()`（滑点超 2× / 回撤 > 8% / 持续负收益触发 `DECAY_DEMOTE` 冻结升实盘），抽离 `_run_stage1_warehouse`，补齐 DuckDB `_connect()` 8 次退避重连，并新增 9 项顶刊与闭环测试（`test_paper_quant_kernels.py`）。

---

## [v0.30.2] — 2026-12-13 · `[Institutional Quant Hardening · 机构级量化数学与风控加固]` · **Lumen OS 1.5**

> [!NOTE]
> **Institutional Research Methodology + Crypto Sector Parity + Fail-Closed Execution Safety / 高盛标准研究方法论重构 + 加密板块全链路对等升级 + 实盘执行安全加固**：彻底根治横截面回测固定扣费失真、样本外方向偷看、美股/加密年化日历错配、重叠预测窗口伪显著与 DSR 自由度膨胀等量化硬伤；落地 LLM 规则单调降级锁、DuckDB 公司行为与混源自动净化、加密 36 合约宽基容量池与 OI 协变量漂移护盾，以及美股/加密双边幂等预写下单与秒级 `KILL_SWITCH` 撤开仓保护。

### English Highlights (v0.30.2)
1. **Institutional Research Methodology & Anti-Leakage Hardening (P0)**
   - **True Turnover-Proportional Cost & Gross/Net Dual Reporting** (`cross_sectional.py`): Replaced fixed per-rebalance fee deduction with actual portfolio weight-turnover cost (`Σ|w_t - w_{t-1}| × fee_one_way` + TradFi short-borrow diagnostic drag), exposing both gross and net returns, average turnover, and executable `long_only_top_excess_ret_pct`.
   - **Zero OOS Leakage (80% IS-Only Factor Direction & Leader Selection)** (`cross_sectional.py`, `ai_central_dispatcher.py`): Factor orientation (`momentum` vs `reversal`) and Stage 2 leaderboard ranking are locked strictly to the first 80% in-sample window; un-simulated rows report `None` rather than copying baseline returns.
   - **Market-Calendar Sharpe Annualization & Newey-West HAC** (`hmm_regime.py`, `cross_sectional.py`): Corrected US equity annualization to regular trading hours (`252 × 6.5h`: `15m=6552, 1h=1638, 1d=252`) while preserving `365 × 24h` for Crypto; applied Bartlett-kernel Newey-West HAC standard errors for overlapping `h > 1` forward horizons.
   - **Unified Bailey & López de Prado (2014) DSR & Paired Champion Gate** (`two_stage_sim.py`, `ai_central_dispatcher.py`, `cta_engine.py`): Unified DSR computation via `overfit_metrics.py`, eliminated `sample_days × 4.0` inflation and order-dependent trial counts, enforced paired same-window incumbent comparison with `data_snapshot_id` fingerprinting, interval-parameterized OOS minimum days (`15m=20d, 1h=25d, 4h=35d, 1d=60d`), and corrected pin-window slippage direction (`1.12×` adverse penalty).
2. **Governance Lock, Data Integrity & Crypto Sector Full Parity (P1)**
   - **Monotonic LLM Governance Lock** (`llm_analyst.py`): Enforced `final_grade = min(rule_grade, llm_raw_grade)` so LLM commentary can never upgrade a rule-engine `CAUTION`/`REJECT` to `PASS`, with full `prompt_sha256` / `response_sha256` / `model_id` audit metadata.
   - **Crypto 36-Perp Capacity Pool, PIT & OI Covariate-Shift Guard** (`data_warehouse.py`, `service.py`, `cross_sectional.py`, `research_os.js`): Added `CRYPTO_BROAD_36_UNIVERSE` (`crypto_broad`) end-to-end across backend, dispatcher (`Core 12 → Unseen 24` same-domain out-of-pool blind gate), and UI; wired `crypto_pit_universe` delisting windows & `1000*` contract-multiplier adjustment into CTA pipelines; added IS/OOS OI coverage shift protection (`oi_covariate_shift_guarded`) and TradFi ETF-vs-Equity group neutralization.
   - **DuckDB Corporate Actions & Mixed-Source Auto-Purger** (`data_warehouse.py`): Added `corporate_actions` table, `audit_panel_data_integrity()` (distinguishing unadjusted integer-ratio splits from high-volume earnings gaps), per-bar multi-granularity `source` preservation, and automatic stale spot/Yahoo mixed-source purging in `maintain_warehouse()`.
3. **Fail-Closed Execution Safety Parity (TradFi & Crypto)**
   - **Idempotent Order Submission & Write-Ahead Intent** (`live_broker.py`, `runner.py`, `crypto_runner.py`): Eliminated `except TypeError` double-submit retry risks via `inspect.signature` probing; added write-ahead `order_intent` / `CRYPTO_LIVE_ORDER_INTENT` logging before order dispatch.
   - **`≤ 1s` `KILL_SWITCH` Open-Entry Cancellation**: Both US (`cancel_open_buy_orders_on_kill`) and Crypto (`cancel_crypto_open_entries_on_kill`) runners immediately cancel unfilled open entry orders within `≤ 1s` upon `KILL_SWITCH` while strictly preserving protective `SELL` / `reduceOnly=True` exits.
   - **Property & Safety Test Suite**: Added 10 institutional property & safety tests in `tests/quant_system/test_goldman_quant_hardening.py`.

### 中文核心更新亮点 (v0.30.2)
1. **机构级研究方法论与防泄漏硬核加固（P0）**
   - **真实换手率扣费与毛/净双口径核算**（`cross_sectional.py`）：将横截面固定逐期扣费替换为真实组合权重换手成本 `Σ|w_t - w_{t-1}| × 单边费率`（含美股空头借券诊断成本），同步输出毛收益、净收益、平均换手率与可直接实盘落地的纯多头超额收益 `long_only_top_excess_ret_pct`。
   - **80% 纯样本内定向与领跑因子筛选（零 OOS 偷看）**（`cross_sectional.py`、`ai_central_dispatcher.py`）：因子方向（正向动量 vs 短线反转）与 Stage 2 榜单排序严格锁定前 80% 样本内；未执行回测的行诚实记为 `None` 不再复用基线收益；前端新增「80% 样本内定向」徽标列。
   - **市场真实交易日历年化与 Newey-West HAC 修正**（`hmm_regime.py`、`cross_sectional.py`）：美股夏普严格按常规盘 `252 × 6.5h`（`15m=6552, 1h=1638, 1d=252`）年化，加密维持 `365 × 24h`；重叠持有期 `h > 1` 自动启用 Bartlett 核 Newey-West HAC 修正 `t_stat` 消灭伪显著。
   - **统一 Bailey & López de Prado (2014) DSR 与同窗配对晋级**（`two_stage_sim.py`、`ai_central_dispatcher.py`、`cta_engine.py`）：统一收口至 `overfit_metrics.py`，移除 `sample_days × 4.0` 自由度膨胀与候选顺序依赖，启用全轮统一试错次数、同窗配对冠军对比与 `data_snapshot_id` 数据指纹；CTA OOS 最小天数门禁按周期参数化（`15m=20天, 1h=25天, 4h=35天, 1d=60天`）并修正窄窗口滑点惩罚方向。
2. **治理红线锁、数据仓体检与加密板块全链路对等升级（P1）**
   - **LLM 规则单调降级锁**（`llm_analyst.py`）：强制执行 `final_grade = min(rule_grade, llm_raw_grade)`，大模型永远无法把规则引擎判定的 `CAUTION`/`REJECT` 抬升为 `PASS`，并留存 `prompt_sha256` / `response_sha256` / `model_id` 全链路审计元数据。
   - **加密 36 合约容量红利池、退市 PIT 与 OI 协变量漂移护盾**（`data_warehouse.py`、`service.py`、`cross_sectional.py`、`research_os.js`）：前后端全链路接入 `CRYPTO_BROAD_36_UNIVERSE`（`crypto_broad`）及 `Core 12 → Unseen 24` 同域未见币种盲测；将 `crypto_pit_universe` 退市窗口与 `1000PEPE` 等合约倍数复权直接接线进 CTA 管线；新增 IS/OOS 持仓量覆盖率漂移门控（`oi_covariate_shift_guarded`）与美股 ETF/个股分组中性化。
   - **DuckDB 公司行为表与混源脏数据自动净化**（`data_warehouse.py`）：新增 `corporate_actions` 表与 `audit_panel_data_integrity()`（自动区分未复权整倍拆股与高换手财报跳空），修复多粒度拼接时单根 `source` 覆盖问题，并在 `maintain_warehouse()` 中自动清除残存现货/Yahoo 混源脏行。
3. **美股与加密双边执行安全对等加固**
   - **幂等防重下单与预写意图账本**（`live_broker.py`、`runner.py`、`crypto_runner.py`）：用 `inspect.signature` 取代危险的 `except TypeError` 双次重试提交；美股与加密下单前均先写入不可篡改预写意图（`order_intent` / `CRYPTO_LIVE_ORDER_INTENT`）。
   - **`≤ 1s` `KILL_SWITCH` 撤开仓保护**：美股与加密守护进程休眠环每秒巡检 KILL 信号，触发后 `≤ 1s` 撤消所有未成交开仓挂单，同时严格保留 `SELL` / `reduceOnly=True` 保护性止损/止盈单。
   - 新增 10 项机构级性质与安全边界单测（`tests/quant_system/test_goldman_quant_hardening.py`）。

---

## [v0.30.1] — 2026-12-13 · `[Hotfix & Experience Upgrade · 重要体验与数据源升级]` · **Lumen OS 1.5**

> [!NOTE]
> **Platform-First Data Sources + Custom `.py` Strategy Studio + Liquid Glass K-Line / 全平台官方源 + 自定义 `.py` 策略工作台 + 毛玻璃 K 线与设置中心联动升级**：修复美股研究台静默降级至免费 Yahoo 源的字段 Bug，全面升级美股 4 券商与加密 7 平台官方数据源优先架构，重构自定义 `.py` 策略 6 关 AST 安检毛玻璃进度弹窗与源码查看器，新增设置中心研究台自动进化三开关联动，并清理策略库遗留空壳与过时文案。

### English Highlights (v0.30.1)
1. **All-Platform Official Data First (Broker-First & Exchange-First)**
   - Fixed the silent `Bar.ts` → `Bar.timestamp` bug in `data_warehouse.py` that caused US equity research syncs to drop Schwab 1m bars and fall back to free Yahoo feeds.
   - Added unified `intraday_bars(1/5/10/15/30/60m)` across all 4 US brokers (**Schwab / IBKR / Alpaca / Tradier**) plus `5y/10y` daily depth for IBKR; US Research OS (`5m / 15m / 1h / 1d` + `$VIX / $TNX`), Footprint, and K-Line charts now route to the active configured broker first (with Yahoo strictly as fallback) and automatically purge stale `yahoo_*` rows in DuckDB.
   - Upgraded Crypto Research OS & Footprint (`Binance / Bybit / OKX` + extended perp venues) to route K-lines, Funding, Open Interest, and recent trades to the active configured exchange first (`binance_fapi_rich` / `bybit_v5_rich` / `okx_v5_rich`), automatically purging stale `binance_vision_rich` mirror rows on pure primary-exchange sync.
2. **Custom `.py` Strategy Studio, 6-Gate Glass Progress Modal & Source Inspector**
   - Rebuilt the custom `.py` plugin workspace into a vertical Material You editor with drag-and-drop upload (tolerant of Windows `.py.txt` / `.pyw` extensions & `dataTransfer.items`), live line/byte telemetry, and Tab indentation.
   - Added structured 6-gate AST audit reporting (`size_syntax`, `import_whitelist`, `sandbox_escape`, `anti_lookahead`, `entry_contract`, `sandbox_load`) with a frosted-glass `0% → 100%` live progress & verdict modal (exact violation line numbers + one-click open-in-editor fix).
   - Added read-only `GET /api/strategies/custom/source` (with path-traversal protection) and an in-app **Source & Audit Inspector Modal** (line-numbered code preview with violation highlighting, copy/download `.py`, edit & re-audit, activate/delete).
   - Fixed `.cfg-feedback` inline `display: block` override that caused the status dot to render as a vertical bar overlapping the first character.
3. **Liquid Glass K-Line Stage, Strategy Catalog Cleanup & Settings Auto-Evolution Sync**
   - Replaced the opaque `#0e1624` K-Line card/canvas backdrop with transparent Lightweight Charts over a translucent frosted-glass aurora stage (`backdrop-filter: blur(22px~28px)`).
   - Retired the legacy lab shell `prismflow_ast_rmt` (with silent auto-migration to `pure_math_cta` in `UserRuntimeConfig`), organized the catalog into **5 Core Strategies + Custom Plugins** with a collapsible drawer for the 9 unvalidated academic baselines, and eliminated all 45 outdated `"11 strategies"` strings across 8 languages + CLI labels.
   - Added a **Research OS Auto-Evolution & Shadow Paper Sync** control card directly inside **Settings → Strategies & Universe**, synced two-way with `/api/research/dispatcher/config` (`auto_enabled`, `allow_factor_incubation`, `auto_shadow_sync`).

### 中文核心更新亮点 (v0.30.1)
1. **全平台官方数据源优先（美股 4 券商 + 加密主力/扩展所）**
   - 根治 `data_warehouse.py` 中 `b.ts → b.timestamp` 静默吞错导致美股研究台被迫降级为 `yahoo_5m_bvc` 的隐患；
   - 为 **Schwab / IBKR / Alpaca / Tradier** 全面补齐多周期 `intraday_bars(1/5/10/15/30/60m)`，美股研究台全周期（`5m / 15m / 1h / 1d` + `$VIX / $TNX`）、Footprint 与看板 K 线全面按当前活跃券商优先，纯券商入库后自动清零旧 `yahoo_*` 混源脏行；
   - 加密研究台与 Footprint 升级为按当前活跃交易所优先（**Binance fapi / Bybit V5 / OKX V5** + 扩展永续所），K 线、资金费率、持仓量与逐笔成交均直连所选平台官方接口，避免切到 Bybit/OKX 仍跨所拉取，并自动清理旧免费镜像行。
2. **自定义 `.py` 策略工作台重构 + 6 关 AST 毛玻璃进度弹窗 + 源码查看器**
   - 彻底修复在线代码编辑器横排挤压问题，升级为垂直大圆角代码工作台 + 虚线拖拽上传带（兼容 Windows 隐藏扩展名 `.py.txt` / `.pyw` 与 `dataTransfer.items`）；
   - 新增 **6 关 AST 安检毛玻璃进度与结果弹窗**（`0% → 100%` 动态进度条 + 逐关打勾 + 通过摘要卡/违规精确行号定位 + 一键载入编辑器修复）；
   - 新增后端 `GET /api/strategies/custom/source`（带防路径穿越校验）与前端 **源码与体检详情查看弹窗**（带行号源码预览、违规行高亮、一键复制/下载、在线编辑重检、运行态高亮）；同步修复提示框首字竖条重叠 Bug。
3. **K 线液态毛玻璃重构、策略库清爽分层与设置页自动进化三开关联动**
   - 去除 K 线卡片与画布不透明死黑底板，TradingView 画布切为透明叠加通透液态毛玻璃极光底；
   - 摘除遗留实验室空壳 `prismflow_ast_rmt`（老配置静默迁移至 `pure_math_cta` 零报错），策略库改为 **默认展示 5 套主力策略 + 自定义 `.py` 策略**、9 套公开学术/未验收基线收进一键折叠区，全仓清零 8 国语言 45 处过时“11 套策略”文案并补齐 CLI 英文映射；
   - 在 **设置 → 策略库与标的池** 新增 **「研究台自动进化与影跑同步」** 双向联动卡片，实时显示 EDFS 门神状态与进化代数 `Gen #N`，统一掌控巡航、LLM 自动孵化新因子与过审自动影跑同步三项开关。

---

## [v0.30.0] — 2026-12-13 · `[Major Release · 重要里程碑更新]` · **Lumen OS 1.5 (Codename: Razor / 剃刀)**

> [!IMPORTANT]
> **Flagship Milestone Release / 跨代际重要更新**：`PrismQuant v0.30.0 · Lumen OS 1.5 (Razor)` 标志着项目从“单机多域工具”正式跃迁为**事件驱动证伪型量化操作系统**——首发我们最引以为傲的 **LLM大模型不规则动态不公平调度机制（EDFS）**，同步完成 **Crypto Alpha-X Phase 0–2 机构级升级**、**预测市场三支柱数学套利重构**、**Project Razor 剃刀计划（首页热路径提速 16.6×）**、**TradingView 专业 K 线内核**、**Android 16 Material You Expressive 全站动效体系**，以及 **13 端本地 LLM大模型 Agent MCP Hub & CLI 全面拉齐**。强烈推荐所有用户升级。

### English Highlights (v0.30.0 · Lumen OS 1.5)

#### 1. Signature Core — Irregular Dynamic Unfair LLM Scheduling (`EDFS: Event-Driven Falsification Scheduler`)
Replacing naive 24/7 static-history polling ("token-burning overfitting factories") with an institutional **event-driven, reverse-biased falsification pipeline** (`quant_system/research_os/edfs/*`, `configs/scheduler_policy.yaml`):
- **Rule 1 · Zero Idle Polling (Irregular Event-Driven State Machine)**: Strictly governed by `SLEEPING → TRIAGING → FUNNEL_RUNNING → TRIPPED`. The scheduler stays dormant with **0 trials / 0 LLM tokens** on static history and wakes only upon 5 quantified triggers (`P0 PAPER_DRIFT` preemptive hijack, `P1 DATA_INGESTED`, `P1 REGIME_SHIFT`, `P2 ALPHA_DECAY`, `P2 MANUAL_HYPOTHESIS`) with per-event cooldown debouncing.
- **Rule 2 · Reverse-Biased 4-Stage Unfair Funnel (Kill Junk at 0 Tokens, Torture Survivors)**: Instead of giving winners extra compute to over-tune parameters, compute is unfairly inverted to ruthlessly falsify survivors:
  | Stage | Compute / Token Quota | Execution Engine | Early-Stop Kill Line |
  |---|---|---|---|
  | **L0 · Static Gate** | `0 LLM Tokens` · Pure CPU (`<2s`) | `PitGate` AST lookahead scan + `<= 4` free-parameter ceiling | Any violation → `KILLED_L0` |
  | **L1 · Fast Screen** | `0 LLM Tokens` · DuckDB/NumPy (`<10s`) | Single-market fast screen with mandatory `1.5×` fee stress & min trade count | Eliminates ~85% friction-negative ideas → `KILLED_L1` |
  | **L2 · Robustness Triage** | `15% Token Share` · Fast LLM tier | `±20%` neighborhood perturbation + economic logic consistency check | Needle-peak parameter islands / contradictions → `KILLED_L2` |
  | **L3 · Red-Team Torture** | `85% Token Share` · Frontier LLM tier | **Top 5% survivors only**: delisted-inclusive PIT full recompute, `2×` slippage shock, cross-market blind test & global DSR gate | Any gate breach → `KILLED_L3`; full pass → `CANDIDATE_PAPER` |
- **Rule 3 · Unbiased Append-Only Denominator Ledger**: Every killed L1+ branch is recorded in an append-only ledger (`L0=0.0`, `L1+=1.0`, adaptive mutation depth `>=1` penalized by `1.5×`) so global DSR `N` never hides survivorship bias.
- **4 Hard Circuit Breakers & `2025+` Holdout Air-Gap Lock**: Hard caps on daily L1+ trials (`50/day`), family mutation depth (`max_mutation_depth=2`, auto-`FROZEN` thereafter), daily token budget (`5M/day`), consecutive errors (`3`), and strict `HoldoutAirGapError` blocking `2025-01-01+` holdout data inside automated scheduling.
- **Dynamic Asymmetric Factor Evolution 2.0 & Terminology Clarity**: Upgraded the Research OS central console with live EDFS telemetry + 4-tier asymmetric compute allocation (`Elite / Challenger / Cold / Purged`), and unified ambiguous "AI" UI/CLI labels across the platform to **LLM**.

#### 2. Crypto Alpha-X Engine Phase 0–2 & High-Leverage Risk Hardening
- **Phase 0 · Discipline & Real Friction (`execution_fsm.py`, `pure_math_cta_crypto.py`, `paper_drift_audit.py`)**: Froze live paper CTA parameters (`CTA_FROZEN_VERSION = "alpha_x_cta_v3_frozen_202612"`), added per-symbol real funding settlement intervals (`1h / 2h / 4h / 8h`), locked CTA hard leverage ceiling to `<= 3×`, and added automated **Paper-vs-Backtest Drift Audits** that fire `P0 PAPER_DRIFT` into EDFS when slippage exceeds `1.5×` or friction diverges.
- **Phase 1 · Anti-Survivorship PIT Archive (`crypto_pit_universe.py`, `data_warehouse.py`, `cta_engine.py`)**: Daily append-only contract universe snapshots (`1,977` records, `662` symbols, `142` tracked delisted contracts including `LUNAUSDT` / `FTTUSDT`), `data.binance.vision` delisted kline/funding backfill, paginated historical funding alignment, and split/multiplier normalization (`1000PEPEUSDT:1000×`, etc.).
- **Phase 2 · Zero-Order Spot-Perp Carry Shadow Ledger & Offline EDFS CTA Experiments (`carry_shadow_ledger.py`, `crypto_cta_experiments.py`)**: Tracks funding-rate carry net APY after VIP0 fees and `1.5×` capital lock without ever sending live orders.
- **40× Extreme Leverage Removed & `>= 5×` Risk Modal (`futures_risk_guard.py`, `runtime_config.py`, `app_panels.js`)**: Permanently removed the `40×` option, capped hard leverage at `<= 30×` (`<= 20×` when sandbox is off), fixed a bug where `Adaptive (auto)` silently re-enabled high-leverage sandbox, and added an 8-language Material You confirmation modal computing exact liquidation distance & `2.2×` buffered stop distance for any fixed leverage `>= 5×`.

#### 3. Prediction Market 3-Pillar Mathematical Overhaul
- **Pillar 1 · Combinatorial & Logical Constraint Arbitrage (`combinatorial_arb.py`)**: Scans NegRisk complete-set Dutch Books (`Σ Ask < $1`) and strike/time monotonicity inversions with full-leg CLOB depth verification.
- **Pillar 2 · Deribit Options Implied Probability Alignment (`deribit_options_pricer.py`)**: Maps Polymarket BTC/ETH threshold markets to Deribit volatility surfaces via Breeden-Litzenberger / barrier formulas, computing super-replication shadow hedges, settlement basis risk, and risk-free-hurdle net APY.
- **Pillar 3 · CLOB 5-Layer Live Gate & Paired Brier Significance (`clob_live_executor.py`, `prediction_ledger.py`)**: Enforces 5-gate readiness, directional sample progress (`N/100`), paired Brier `CI95` statistical power checks, correlated exposure caps, and 5-minute shadow control group isolation. Rebuilt the Prediction UI under Material You partitioned cards.

#### 4. Lumen OS 1.5 — Project Razor (`剃刀计划`) Full-Stack Performance Benchmarks
| Measured Metric | Before (v0.20.1) | After (v0.30.0 · Lumen OS 1.5) | Gain |
|---|---|---|---|
| `GET /` Warm HTML (Gzip) | `28.3 ms` (`Connection: close`) | **`1.70 ms`** (`HTTP/1.1 keep-alive` reused) | **16.6× faster** |
| Fingerprinted `/static/*?v=<hash>` | `no-cache` round-trip every reload | **`public, max-age=31536000, immutable`** | **0 HTTP round-trips** |
| Unchanged `/api/status` Polling | ~150 KB re-sent + full DOM redraw | **`304 Not Modified` (0 bytes)** across seconds | **Zero payload & redraw** |
| Warm `build_status_payload()` | `17.3 ms` | **`10.45 ms`** avg (`10.14 ms` min) | **~40% faster** |
| Crypto Matrix Pool Switch (`TradFi / Alpha`) | 5–15s blocking REST scan, no loader | **0ms memory / ~10ms disk snapshot** + frosted veil | **Up to 500× faster** |

- Backend optimizations: Pre-compressed `_load_index_html_cached`, HTTP/1.1 Keep-Alive (`daemon_threads=True`), volatile clock stripping for cross-second ETag stability, `@lru_cache` NYSE holiday `frozenset`, `(path, mtime_ns, size)` journal read cache, and zero-copy read-only JSON cache in `status_builder.py`.
- Frontend optimizations: `<link rel="preload">` + `defer` non-blocking script pipeline, `document.hidden` background tab throttling, hidden-domain DOM render pruning (`pqFlushDeferredUsRender`), CSS `content-visibility` isolation, and 3-tier Stale-While-Revalidate crypto pool switching.

#### 5. Lumen OS 1.5 Design, TradingView K-Line & M3 Expressive Motion
- **TradingView Lightweight Charts Engine (`kline_chart.js`)**: Replaced legacy canvas charts with an adapted institutional K-line engine featuring responsive price-axis precision, indicator overlays, and fixed historical drag-back snap bugs.
- **Material You Expressive Motion & Polish (`styles.css`, `onboarding.js`, `research_os.js`)**: Rebuilt Settings UX & input contrast, added Crypto Review & Logs parity with US Equities, added 10 randomized bilingual quant slogans on the 3D Unlock Portal, added damped spring open/close + staggered reveal animations for the Research OS LLM Dispatcher drawer, and respected `prefers-reduced-motion`.

#### 6. 13-Client Local MCP Hub & Complete CLI Parity
- **13 Local Agent Clients (`skill_exporter.py`, `routes_agent_harness.py`)**: Added native one-click MCP setup for **ZCode**, **Hermes**, and **OpenClaw** (now **13 local clients**).
- **CLI Full Alignment (`__main__.py`, `quant_system/cli/*`)**: Added top-level & REPL commands `perp drift|carry|pit`, `predict arb|deribit|gates`, `scheduler status|tick|reset` (EDFS), and `survival [status|observe|clear]`, and purged remaining legacy Frontier Lab / `10-MCP` strings.

#### 7. Critical Bug Fixes
- Fixed Encryption/Crypto domain hiding the shared top **Survival-First** card renderer (preventing stuck `-- / 100` loading state).
- Fixed clicking `Adaptive (auto)` leverage silently re-enabling `futures_allow_high_leverage_sandbox`.
- Fixed K-line chart snapping back to the latest candle while dragging through historical bars.
- Fixed Settings numeric input contrast, hardware stress button non-responsiveness, Prediction market blank refresh race, and untagged static CJK text in `index.html`.

---

### 中文更新摘要（v0.30.0 · Lumen OS 1.5 · 代号「剃刀」）

> **里程碑版本说明**：`v0.30.0 · Lumen OS 1.5` 是一次从量化内核到交互速度的全面换代——正式确立 **「LLM大模型不规则动态不公平调度（EDFS）」** 作为科研中枢，同步完成加密货币、预测市场、K 线引擎、性能剃刀计划与 CLI/MCP 13 端生态的全栈拉齐。

#### 1. 核心王牌：Lumen OS 1.5 · LLM大模型不规则动态不公平调度机制（EDFS）
彻底告别传统 24 小时死板轮询（对着静态历史数据空转烧 Token、甚至“偏心调参赢家”演变成涡轮增压过拟合制造机），在 [quant_system/research_os/edfs/](quant_system/research_os/edfs/) 与 [configs/scheduler_policy.yaml](configs/scheduler_policy.yaml) 中落地机构级 **事件驱动漏斗证伪调度器（EDFS）**：
- **铁律一 · 无新信息不唤醒（不规则事件驱动状态机）**：严格运行 `SLEEPING → TRIAGING → FUNNEL_RUNNING → TRIPPED` 四态机；数仓无新数据且市场未换挡时老实休眠（0 试验、0 Token）；仅由 5 类量化阈值事件唤醒（`P0 PAPER_DRIFT` 最高优抢占、`P1 DATA_INGESTED`、`P1 REGIME_SHIFT`、`P2 ALPHA_DECAY`、`P2 MANUAL_HYPOTHESIS`），内置按类型冷却防抖。
- **铁律二 · 算力反向倾斜四级早停漏斗（动态不公平处决假货）**：不把算力倾斜给赢家去继续调参，而是 **90% 劣质假设在 0 Token 阶段当场秒杀，把 85% 旗舰模型算力全部砸在 Top 5% 幸存者的红队酷刑上**：
  * **L0 静态物理门禁**（`0 LLM Token`，纯 CPU `<2s`）：`PitGate` AST 未来函数扫描 + 自由参数硬上限 `<= 4`；
  * **L1 极速粗糙筛选**（`0 LLM Token`，DuckDB/NumPy `<10s`）：强制叠加 `1.5×` 手续费压力与最小交易笔数校验，淘汰 ~85% 覆盖不了摩擦的假设；
  * **L2 参数稳健性与逻辑质询**（`15% Token` 轻量模型）：参数邻域 `±20%` 扰动检测针尖孤岛 + 代码与经济学假设一致性核查；
  * **L3 重型红队酷刑**（`85% Token` 旗舰模型）：仅放行 Top 5%，执行含退市股 PIT 全量重算、`2×` 滑点冲击、跨市场盲测与全局 DSR 门禁，全过方入 `CANDIDATE_PAPER` 等候人工审批。
- **铁律三 · Append-Only 无偏记账与四道硬熔断**：早停死掉的 L1+ 分支全部强制计入有效试验分母（`L0=0.0`、`L1+=1.0`、自适应变异乘以 `1.5×` 惩罚系数），从根源堵死幸存者偏差；焊死每日 L1+ 次数上限（`50/天`）、同族变异代数上限（`max_mutation_depth=2` 超限永久 `FROZEN`）、每日 Token 硬预算（`500 万`）、连续 3 次报错熔断，以及 **`2025-01-01+` 样本外留出集物理气隙锁（`HoldoutAirGapError`）**。
- **全站正名**：将系统前后端与 CLI 中泛化的「AI」字样统一规范为 **「LLM大模型」**，研究台同步升级「动态不公平择优因子进化 2.0」与 EDFS 实时门神遥测。

#### 2. 加密货币 Alpha-X 引擎 Phase 0–2 升级 & 40× 极端杠杆彻底移除
- **Phase 0（纪律冻结与真实摩擦）**：冻结线上模拟盘 CTA 参数版本（`alpha_x_cta_v3_frozen_202612`）、补齐逐币真实资金费率结算周期（`1h / 2h / 4h / 8h`）、焊死 CTA 趋势硬杠杆 `<= 3×`，上线 **模拟盘 vs 同日回测漂移审计（`paper_drift_audit.py`）**，滑点超 `1.5×` 或成本偏差超容忍带自动触发 EDFS `P0 PAPER_DRIFT` 验毒。
- **Phase 1（反幸存者偏差 PIT 归档）**：上线每日只追加合约快照（本机已归档 `1,977` 条、`662` 个标的、跟踪 `142` 个已下架合约含 `LUNAUSDT` / `FTTUSDT`）、`data.binance.vision` 历史退市归档回补、分页真实资金费率回补与 `1000PEPEUSDT:1000×` 等拆合乘数校正。
- **Phase 2（零下单现期套息影子账本 & 离线 EDFS 实验）**：上线 `carry_shadow_ledger.py`（扣除 VIP0 摩擦与 `1.5×` 资本占用后的套息净年化追踪，绝不实盘下单）与受 `2025+` 气隙锁保护的加密 CTA 离线实验模块。
- **40× 砍除与 `>= 5×` 风险弹窗**：永久移除 40× 极端杠杆，全局封顶 `<= 30×`（未开高倍沙箱 `<= 20×`）；修复点击「自适应」误开高倍沙箱的隐患；任何 `>= 5×` 固定杠杆设置均强制弹出 8 国语言 Material You 风险确认弹窗，实时演算精确强平距离与 `2.2×` 缓冲止损上限。

#### 3. 预测市场三支柱数学体系重构
- 从“猜事件方向”彻底升级为 **组合/逻辑约束套利（互斥完备集 + 单调性倒挂）+ Deribit 期权隐含概率对齐（超级复制对冲、结算基差风险与无风险利率净年化门槛）+ CLOB 5 重实盘安全门禁（100 笔定向样本、配对 Brier `CI95` 统计效力与 5m 影子对照组隔离）**，并按 Android 16 Material You 深度重构预测市场分区界面。

#### 4. Lumen OS 1.5 性能「剃刀计划（Project Razor）」实测成果
- 首页 `GET /` 热路径耗时从 `28.3 ms` 压降至 **`1.70 ms`（提速 16.6×）**，启用 HTTP/1.1 `Keep-Alive` 连接复用与预压缩内存缓存；
- 指纹静态资源 `/static/*?v=<hash>` 启用 `immutable` 一年强缓存（二次刷新 0 HTTP 往返），裸路径保持 `no-store` 防脏读；
- `/api/status` 算 ETag 时剥离秒级墙钟字段，实现跨秒稳健 **`304 Not Modified`（0 bytes、零解析、零 DOM 重绘）**；
- `build_status_payload()` 通过 `@lru_cache` 交易日历、日志文件 `(path, mtime_ns, size)` 缓存与只读零拷贝 JSON 缓存，热耗时从 `17.3 ms` 降至 **`10.45 ms`（提速 ~40%）**；
- 前端 `<link rel="preload">` + `defer` 并行无阻塞加载、`document.hidden` 后台标签零空转、隐藏域 DOM 剪枝、`content-visibility` 布局隔离；衍生品三大资产池切换升级为 **0ms 内存瞬切 / ~10ms 读盘秒切 + 毛玻璃双环加载遮罩**。

#### 5. Lumen OS 1.5 视觉重塑、TradingView 专业 K 线与物理动效体系
- 全面接入深度魔改适配的 **TradingView Lightweight Charts 专业 K 线内核**（修复历史回拖弹回、价格轴对齐与缩放毛刺）；
- 补全加密域「复盘与日志」完整对齐美股、重排设置中心逻辑与高对比度控件、解锁门户新增 10 句中英双语量化格言随机轮换；
- 打造全站 **M3 Expressive 物理动效体系**：研究台「LLM大模型调度台」双向弹簧弹出/阻尼收起与子模块错峰入场、毛玻璃加载遮罩、触感按压回弹，完整支持 `prefers-reduced-motion` 无障碍降级。

#### 6. 13 端本地 LLM大模型 Agent MCP Hub & CLI 全面拉齐
- MCP Studio 新增 **ZCode**、**Hermes**、**OpenClaw** 原生一键接入（累计 **13 端**）；
- 顶层命令行与 `pquant console` 交互台全面补齐 `perp drift / carry / pit`、`predict arb / deribit / gates`、`scheduler status / tick / reset`、`survival [status | observe | clear]`，并彻底清除 CLI 中残留的旧前沿实验室与 `10 端` 字样。

#### 7. 关键 Bug 修复
- 修复加密域「生存优先 · 容错边际」全局顶部条因隐藏域 DOM 剪枝被跳过而长期卡在 `-- / 100` 加载态且展开空白的问题；
- 修复衍生品矩阵切池等待过久且无加载提示的问题、修复 K 线历史回拖自动跳回最新柱的问题、修复设置页数值输入框对比度不足与硬件压测按钮无响应问题、修复解锁页静态中文未标 `data-i18n` 问题。

---

## [v0.20.1] — 2026-12-10 · `[Hotfix · 紧急热修复补丁]`（修复设置抽屉多个面板下拉框与输入框空白 Bug）

> [!CAUTION]
> **Critical Hotfix / 重要热修复补丁**：建议所有 `v0.20.0` 用户立即升级至 `v0.20.1`。

### English Summary (v0.20.1)
- **Fixed Blank Settings Drawer Panels (`onboarding.js`, `app_panels.js`)**: Fixed a `ReferenceError: snap is not defined` inside `populateCtaStrategyGuide(cfg)` that aborted `populateSettingsDrawer(snap)` mid-execution and left downstream `.pq-select` dropdowns and numeric inputs blank across **AI Model Gateway**, **Perps Risk & Alpha-X**, **Diagnostics & CLI**, and **Venues & K-Line Sources**.
- **Fault-Isolated Settings Initialization**: Updated `populateCtaStrategyGuide(cfg, strategyCatalog)` to accept `strategyCatalog` explicitly, wrapped the call in `try/catch` isolation inside `populateSettingsDrawer`, and added a regression guard test (`test_onboarding_cta_guide_no_undefined_snap_reference`).

### 中文更新摘要（v0.20.1）
- **紧急修复设置抽屉多页面空白 Bug（`onboarding.js`、`app_panels.js`）**：修复 `populateCtaStrategyGuide(cfg)` 中误引用未定义变量 `snap.strategy_catalog` 触发 `ReferenceError`，导致 `populateSettingsDrawer(snap)` 中途异常中断、进而引发 **AI 模型网关、合约风控与 Alpha-X、诊断与终端、交易渠道 K 线源** 等多个设置页下拉选单和参数输入框全部空白的严重回归问题。
- **防崩塌隔离与回归门禁**：改为显式传参 `populateCtaStrategyGuide(cfg, snap.strategy_catalog)` 并在 `populateSettingsDrawer` 中增加 `try/catch` 异常隔离护栏，同时补充自动化防回归单测。

---

## [v0.20.0] — 2026-12-10 · `[Major Release · 重要更新]`（跨代际架构瘦身 · CTA 策略进化与自定义 `.py` 策略插件 · Android 16 Material You 全站重塑 · 3D 光学三棱镜零信任登录门户 · CLI Lumen OS 升级）

> [!IMPORTANT]
> **Major Milestone Release / 重要里程碑大版本更新**：`v0.20.0` 是自 `v0.13.0` 以来的跨代际重要更新——完成了 18 万行代码 A+B+C 全量重构瘦身、全新开放支持自定义/第三方 `.py` 策略插件（强制 AST 安全沙箱 + 防未来函数扫描）、全站 Android 16 Material You 视觉重构（支持一键切回经典风格）、60fps 3D 光学三棱镜零信任登录门户与防篡改认证闭环，以及 CLI 操作台 Lumen OS 全面升级。强烈推荐所有用户升级至此版本。

### English Highlights (v0.20.0)

#### 1. Codebase Slimming, Removals & A+B+C Structural Refactoring
- **180k-LOC Bloat Remediation**: Audited and refactored legacy monolithic scripts, eliminated duplicate wrappers and dead paths, tightened module boundaries, and enforced automated architectural governance (`scripts/check_module_contracts.py` — **198 controlled modules, 649 module-level edges, 0 violations**).
- **Removed — Legacy Frontier Lab & 10D Experimental Math Manifold (`quant_system/experimental/*`, `frontier_lab.js`, ~11k LOC)**:
  - Permanently retired the US Equities "Frontier Lab" tab and 20 experimental high-dimensional math modules (TDA persistent homology, Wasserstein manifold, Koopman DMD, Rough Signature, Hawkes contagion, Quantum Lab Pipeline, symbolic self-evolver, etc.).
  - **Why**: High-DOF speculative math in the trading decision layer increases out-of-sample fragility, opaqueness, and compute bloat without proven live alpha. All verifiable, causal research workflows now live cleanly inside the unified **Research Desk (Lumen OS 6-step pipeline)**, **6-Layer Risk Command Center**, and **Custom `.py` Strategy Plugins**.
- **Frontend Modularity**: Extracted `onboarding.js` and `settings_extras.js` cleanly into a deterministic 9-module static pipeline (`scripts/frontend_audit.py` — **1,044 DOM i18n keys, 0 undefined across all 8 languages**).

#### 2. CTA Strategy Evolution & Open Custom `.py` Strategy Plugin Architecture
- **Custom / Third-Party `.py` Strategy Plugins (`quant_system/strategy/custom_loader.py`, `routes_trading_settings.py`)**:
  - Users can now import their own or third-party `.py` strategies directly without needing an AI Agent/MCP bridge — via **Settings → Strategies & Universe** (upload `.py`, paste code online, rescan `runtime/user_strategies/`, download ready-to-run template `custom_vol_momentum_demo.py`) or CLI (`strategy import <file.py>`, `strategy template`, `strategy reload`, `strategy remove <id>`).
  - **Mandatory AST Dual Audit (Fail-Closed)**: Blocks unsafe system/network/IO imports & calls (`os`, `subprocess`, `socket`, `requests`, `eval`, `exec`, `open`, dunder sandbox escapes) AND statically rejects lookahead bias (`.shift(-k)`, `.bfill()`, `fillna(method='bfill')`) with exact line-number diagnostics. Imported plugins default to `paper_only`, normalize weights to `[0, 1]`, and remain guarded by all 6 hard risk layers.
- **CTA Portfolio & Risk-Layer Evolution (`config_defaults.py`, `research_os.js`)**:
  - Upgraded from blind grid-tuning to institutional portfolio/risk-layer controls: **Volatility Targeting** (inverse-vol weighting), **Cross-Asset Correlation Cluster Damping**, **Rebalance Stride & Turnover Buffer**, and **Custom Date Range Fast Backtest** (blazing-fast Stage A vs Stage B with 80/20 OOS holdout discipline).
  - Added starter baseline CTA presets (`Conservative` / `Balanced` / `Aggressive`) in Settings & Onboarding for reproducible benchmarking and user-driven iteration.

#### 3. Zero-Bypass Local Admin Auth, 3D Optical Prism Portal & 5-Step Onboarding
- **Hardened Optional Local Admin Lock (`quant_system/dashboard/auth.py`, `sovereign_vault.py`)**:
  - Salted `scrypt` password hashing, `HttpOnly` session cookies, 5-attempt lockout, and **Anti-Tamper Seal (`AUTH_TAMPER_LOCKED`)** — deleting `dashboard_auth.json` on disk can no longer bypass admin protection to steal stored broker keys.
  - **Real Recovery Flows**: Online password reset via bound **Authenticator 6-digit TOTP** (`POST /api/auth/reset-totp`, with double-entry password confirmation) OR irreversible **Factory Reset** (`POST /api/auth/factory-reset` requiring `RESET-PRISMQUANT`, triggering `KILL`, zeroizing vault memory, and wiping all local broker/AI secrets & configs).
  - Explicit password safety warnings across Web Settings, Onboarding Step 2, and CLI `auth enable`, strongly recommending immediate Authenticator setup while preserving user freedom to toggle MFA.
- **60fps Interactive 3D Optical Prism Login Portal & 5-Step Onboarding (`onboarding.js`, `styles.css`)**:
  - Full-screen split-screen Android 16 Material You portal featuring a zero-dependency pure-Canvas 3D translucent glass prism with chromatic dispersion beams, 3D orbital rings, depth particles, and damped mouse 3D parallax; time-of-day randomized greetings; built-in **Quant Beginner Handbook (`docs/QUANT_BEGINNER_GUIDE.md`)** and Zero-API Sandbox launch mode.

#### 4. Android 16 Material You Full-Site Refactor & Dual UI Style Switcher
- **Unified M3 Expressive Design System + Classic Style Switcher (`styles.css`, `app_core.js`)**: Rebuilt Settings, Risk Center, Overview, Research OS, and Mission Control under Material You expressive tokens (`22px–24px` surfaces, pill controls, rounded tables, zero visual voids), while preserving **Classic Aurora Glass** as a 1-click selectable UI style in Settings → General & Appearance.
- **Zero-Gap Layouts**: Restored full **3×2 6-card symmetry** across all Risk Center domains (All / US Equities / Crypto) and expanded Research OS hero telemetry into a dense **2×6 12-KPI diagnostic matrix**.

#### 5. CLI Console Lumen OS Upgrade & 10-Client AI Agent MCP Hub
- **Lumen OS Interactive CLI (`quant_system/cli/console.py`, `telemetry_cmds.py`, `config_cmds.py`)**: Added/upgraded `risk [all|tradfi|crypto|tail]`, `cta [show|preset|set]`, `strategy [list|import|template|reload|remove]`, `agent [list|status|init]`, `book <SYM>`, `fast-backtest`, `auth [status|enable|disable|factory-reset]`, `academy [1-6|all]`, and 5-step `wizard` with Tab completion.
- **Expanded Local MCP Clients**: Added native one-click MCP setup support for **WorkBuddy**, **Alibaba Qoder**, and **Kimi Code** (now **10 local AI coding clients**).

#### 6. Key Bug Fixes
- **Schwab US 23H Extended-Hours Quote Freeze**: Merged fresher `node["extended"]` quotes/timestamps in `trading_terminal/service.py`, resolving frozen NVDA quotes during overnight/pre-market sessions.
- **Trading Terminal K-Line First-Frame Half-Width Flash**: Removed `280px` fallback lock in `trading_terminal.js`, added `_TT.active` + `ResizeObserver` guard, and added a session-scoped **1-Click Fast Live Order** switch (while keeping backend 4-layer safety gates intact).
- **UI & Security Polish**: Fixed Chrome/Edge `:-webkit-autofill` gray box in Material You login fields, fixed `.sgroup-card` CSS margin collapse causing warning banners to hug the top border, fixed left hero headline line wrapping, fixed custom strategy frontend POST calls (`postJsonApi`), and verified zero CJK leakage & zero emoji contracts across all 8 languages.

---

### 中文更新摘要（v0.20.0）

> **里程碑版本说明**：本次改动跨越架构瘦身、策略进化、自定义插件体系、全站 Material You 重塑、3D 光学三棱镜零信任认证与 CLI 升级六大维度，因此从 `v0.13.0` 正式跃迁至 **`v0.20.0`**（遵循 SemVer 严格递增规范）。

#### 1. 18 万行代码臃肿治理、模块精简移除与 A+B+C 全量重构瘦身
- **全仓瘦身与模块契约门禁**：对历史 18 万行代码执行系统性 A+B+C 重构瘦身，剥离冗余胶水与历史死路径，强化分层边界与静态契约校验（`scripts/check_module_contracts.py`：**198 个受控模块、649 条模块依赖边、0 违规**）。
- **明确移除 — 美股「前沿实验室（Frontier Lab）」与十维实验数学流形模块（`quant_system/experimental/*`、`frontier_lab.js`，累计清理约 1.1 万行）**：
  - 正式下线美股顶栏「前沿实验室」入口及其背后的 20 个高维实验数学模块（TDA 持续同调、Wasserstein 流形、Koopman DMD、Rough Signature、Hawkes 传染模型、Quantum Lab Pipeline、符号自进化等）。
  - **取舍原因**：高自由度的炫技型学术模型直接介入交易决策层极易导致样本外脆弱、黑盒不可解释与维护膨胀，反而干扰真实交易纪律。所有可实证、严格因果的研究与风控能力已全面收拢至 **Lumen OS 6 步研究台**、**独立 3×2 六层风控中心** 与 **自定义 `.py` 策略插件体系**。
- **前端模块化与 8 语种零泄漏**：拆分独立 `onboarding.js` 与 `settings_extras.js`，形成 9 模块确定性静态加载链路（`scripts/frontend_audit.py`：**1,044 个 DOM i18n 键、8 国语言全齐、0 未定义**）。

#### 2. CTA 策略体系进化 & 自定义 / 第三方 `.py` 策略插件开放
- **原生支持导入自定义 / 第三方 `.py` 策略（[custom_loader.py](quant_system/strategy/custom_loader.py)）**：
  - 彻底告别“想加策略只能先接 AI Agent MCP”的局限：在 **设置 → 策略库与标的池** 中可直接 **上传 `.py` 文件、在线粘贴源码保存、下载开箱即跑的标准模板（`custom_vol_momentum_demo.py`）**，或直接把文件拖入 `runtime/user_strategies/` 后点「重新扫描目录」热加载；CLI 同步支持 `strategy import / template / reload / remove`。
  - **导入前强制 AST 双重安检（Fail-Closed）**：严格拦截高危系统/网络/文件 I/O（`os`、`subprocess`、`socket`、`requests`、`eval`、`exec`、`open`、dunder 沙箱逃逸），并静态拦截 `.shift(-k)`、`.bfill()` 等未来函数（精确报错到行号）；导入后默认模拟盘准入、自动归一化权重，并全程受六层硬风控兜底。
- **CTA 组合与风控层科学进化**：摒弃盲目网格过拟合，落地 **波动率目标倒数加权（Volatility Targeting）**、**跨品种相关性聚类降权**、**调仓步长与换手缓冲带**、**自定义日期极速回测（Stage A vs Stage B）** 及 3 档起手基线参考模板，供用户自由回测、盲测与迭代调教。

#### 3. 3D 光学三棱镜零信任登录门户、防删文件篡改闭环与 5 步新手引导
- **真安全零绕过管理员认证（`auth.py` + `sovereign_vault.py`）**：
  - 采用 `scrypt` 随机盐哈希 + `HttpOnly` 会话 Cookie + 5 次失败锁定 + **防删文件篡改锁（`AUTH_TAMPER_LOCKED`）**——即使恶意删除本机 `dashboard_auth.json` 也绝无法绕过密码白嫖已托管的券商 API 密钥。
  - **两条正规恢复通道**：① 通过已绑定的 **Authenticator 6 位动态码在线重置密码**（含新密码二次确认校验）；② 不可逆 **恢复出厂设置**（须输入 `RESET-PRISMQUANT`，自动触发 `KILL`、清零金库并彻底擦除所有密钥与配置）。
  - 在设置、引导 Step 2 与 CLI `auth enable` 同步强化安全告知：保留用户自由开关 MFA 的选择权，同时强烈推荐设完密码后立即绑定身份验证器应用以防遗忘锁定。
- **60fps 交互式 3D 光学三棱镜视觉舞台 & 新手科普体系**：
  - 零外部依赖纯原生 Canvas 3D 渲染引擎（半透明立体玻璃三棱镜 + 5 束色散光谱 + 3D 倾斜星轨环 + 鼠标阻尼 3D 视差倾斜）+ 按时段随机问候语（彻底移除违和缩写）。
  - 新增全屏 5 步新手引导向导（0 API 沙盒模式 vs 实盘接入）与内置《[新手量化知识科普手册](docs/QUANT_BEGINNER_GUIDE.md)》。

#### 4. Android 16 Material You 全站重构 & 双 UI 风格自由切换
- **Material You (M3 Expressive) 全站统一 + 经典风格回归**：全站升级安卓类原生 Material You 视觉规范（大圆角容器、胶囊控件、全站圆角表格、零大块留白），并在 **设置 → 通用与外观** 新增「界面设计风格」切换开关，支持一键在 **Android 16 Material You** 与 **经典流光玻璃（Classic Aurora Glass）** 间自由切换。
- **零空洞对称重构**：修复加密/美股风控中心右下角缺口，实现全市场 **3×2 六层完整对称矩阵**；研究台顶部升级为 **2×6 12-KPI 深度诊断矩阵**。

#### 5. CLI 操作台 Lumen OS 全面升级 & 10 端本地 AI Agent MCP
- **CLI 操作台（`prismquant console`）**：全面对齐 Web 能力，新增/升级 `risk`、`cta`、`strategy [list|import|template|reload|remove]`、`agent`、`book`、`fast-backtest`、`auth`、`academy` 与 5 步 `wizard`。
- **本地 MCP 接口扩容**：新增 **WorkBuddy**、**阿里 Qoder**、**Kimi Code** 原生配置支持，覆盖 10 大本地 AI 编程客户端。

#### 6. 核心 Bug 修复清单
- 修复美股独立下单面板在 23H 夜盘/盘前时段价格卡死不更新的 Bug（合并嘉信最新 `extended` 实时报价与时间戳）；
- 修复独立交易终端 K 线板首次打开瞬时半宽闪屏的 Bug，并在实盘模式新增会话级「实盘 1 键快速下单」开关（后端 4 重硬门禁不变）；
- 修复 Material You 登录框浏览器自动填充灰蓝丑框、设置卡片警告条顶部外边距塌陷贴边、左侧大标题「锻造」断字换行、忘记密码缺少确认密码框以及自定义策略前端 `postJsonApi` 调用问题。

---

## [v0.13.0] — 2026-12-09（快速回测台 · 研投影跑实盘闭环 · 美股 12 板块 & 四维因子矩阵 · 前端拆包与 Web 传输现代化）

### English Highlights (v0.13.0)
- **Standalone Fast Backtest Workbench (`Stage A vs Stage B` · `#rosPane-simulation`)**: Added a dedicated 4th pipeline step in Research OS featuring custom AST formula input + classic factor presets, collapsible microstructure friction parameters (`Taker/Maker`, spread, queue fill prob, funding/borrow, high-vol scale, max-DD halt), dual Stage A vs Stage B KPI comparison cards, overlaid dual equity curve Canvas with Reality Gap shading, 5-component friction waterfall breakdown, multi-fold Walk-Forward OOS table, and 4-state HMM regime attribution table.
- **Research-to-Shadow-to-Live Candidate Closed Loop (`shadow_paper_bridge.py`, `routes_research_os.py`)**: Extended `ShadowPaperBridge` to deploy custom AST factor strategies (`POST /api/research/shadow/deploy-factor`), execute forward paper stepping with real quote spreads and causal rolling Z-score signals, track live-gate readiness, and export SHA-256 fingerprinted live candidate packages awaiting explicit human approval (`POST /api/research/shadow/promote-candidate`, `GET /api/research/shadow/live-candidates`). Unified all license notices to **Apache License 2.0**.
- **US 12-Sector Live Heatmap & Extended-Hours Index ETF Proxy (`mtm_service.py`)**: Added real-time 11 GICS SPDR sector ETFs + `SMH` semiconductor heatmap strip (`#usSectorsStrip`) with sort/collapse memory and click-through K-line navigation; automatically surfaces transparent ETF proxy moves (`QQQ` / `SPY` / `DIA`) with implied point deltas during US pre-market and after-hours sessions.
- **4-Dimensional Factor Diagnostic Matrix (`factor_lab.py`, `research_os.js`)**: Upgraded `evaluate_factor_expression()` with pure-math causal diagnostics across **Risk Layer**, **Lifecycle & IC Decay**, **Correlation Profile**, and **Recommendation Quality**, rendered as a 2×2 Bento diagnostic grid, and removed all legacy personalized wording across backend & UI.
- **Modern Web Transport & Frontend Architecture Hardening (`server.py`, `app_panels.js`, `styles.css`)**:
  - Split `app_panels.js` (605 KB -> 485 KB) into `frontier_lab.js` and `settings_extras.js` with zero audit warnings;
  - Cut redundant CSS `!important` rules by 77% (156 -> 36) and cleared all core `impeccable` UI anti-patterns;
  - Added automatic `?v=<mtime_hash>` cache busting, pre-compressed `gzip` (~3.7x smaller), `ETag` `304` negotiation, and a unified SSE stream (`GET /api/stream/events`);
  - Added pure-stdlib SQLite WAL incremental audit event indexing (`quant_system/engine/event_index.py`) and safe log rotation.
- **Live Ops & UI Bug Fixes**: Added 7-day Schwab OAuth2 refresh-token lifecycle tracking (`schwab_oauth.get_token_health()`) with `<24h` topbar/L1 renewal alerts; fixed Risk Center event-stream vertical clipping (`.rc-ev-item` `flex-shrink: 0`) and full 8-language locale parity (`de/es/fr/ja/ko.json` key structure); unified Research OS focus symbol control to `.pq-select` with portal-safe rendering; fixed Binance Independent Trading Terminal clock jitter via monotonic quote timestamps (`_monotonicQuoteTimeMs`).

### 中文更新摘要（v0.13.0）
- **独立「快速回测（Stage A vs Stage B）」工作台**：在研究台新增第 4 步「快速回测」独立界面（`#rosPane-simulation`），支持自定义 AST 因子公式与经典因子预设、可折叠真实微结构摩擦参数、Stage A 向量化快筛 vs Stage B 高保真仿真双卡对比、双净值曲线 + Reality Gap 损耗瀑布图、多折 Walk-Forward 样本外检验与 4-State HMM 分体制大圆角拆账表。
- **打通「Lumen OS 研究台 → 模拟盘前向影跑 → 实盘待审候选包」全闭环**：扩展 `ShadowPaperBridge` 与 `/api/research/shadow/deploy-factor`、`/promote-candidate`、`/live-candidates`，支持将研究台快速回测/自定义 AST 因子一键热部署至隔离模拟盘影跑，达标后导出带 SHA-256 参数指纹的**实盘待人工审批候选策略包**（严守人工解锁与 6 层硬风控）；全站版权协议统一对齐为 **Apache License 2.0**。
- **美股 12 大板块实时热力条 & 盘前指数 ETF 代理**：`mtm_service.py` 新增 11 大 GICS 行业 ETF + `SMH` 半导体实时板块矩阵（支持涨跌幅排序、折叠记忆与点击直达 K 线）；美股盘前/盘后大盘指数常规点位静止时，自动透出 `QQQ / SPY / DIA` 隐含点数与 ETF 代理涨跌。
- **因子研究四维深度诊断矩阵 & 全仓文案专业化**：`evaluate_factor_expression()` 新增纯数学因果 **风控层、生命周期与衰减、相关性画像、推荐质量** 4 大维度并以 2×2 Bento 矩阵展示，彻底清扫全仓个人化残留表述。
- **Web 传输层现代化、前端巨石拆包与 SQLite WAL 事件索引**：
  - 从 `app_panels.js`（605 KB → 485 KB）安全拆出 `frontier_lab.js` 与 `settings_extras.js`，`frontend_audit.py` 945 键 0 警告通过；
  - 清理 77% 冗余 CSS `!important`（156 → 36）并清零全部核心 `impeccable` UI 反模式；
  - `server.py` 全面上线自动 `?v=<hash>` 防缓存、内存预压缩 `gzip`（约 3.7× 压缩比）、`ETag` 304 协商与统一 SSE 事件流（`GET /api/stream/events`）；
  - 新增纯标准库 SQLite WAL 增量审计事件索引与超大历史日志安全归档（`quant_system/engine/event_index.py`）。
- **实盘运维预警与高频体验修复**：新增嘉信 Schwab 7 天 OAuth2 刷新令牌剩余寿命监控（`<24h` / 过期于顶栏与风控 L1 卡片预警并一键跳重授权）；修复风控中心右侧事件流纵向腰斩截断与 5 外语语言包错层覆盖全 8 语种；将研究台「焦点标的」统一为 `.pq-select` 自研下拉选单并修复门户重绘裁剪；修复币安独立下单界面盘口/逐笔双时钟源导致的秒数来回横跳 Bug。

---

## [v0.12.0] — 2026-12-09（独立一级风控中心 · 美股三大指数大盘条 · Material You 全站重构 · Ollama 离线熔断自净）

### English Highlights (v0.12.0)
- **Dedicated Top-Level Risk Center (`GET /api/risk/overview`, `risk_overview.py`, `risk_center.js`)**: Promoted a standalone, permanently pinned **Risk Center** tab across both US Equities and Crypto domains with a 0–100 Survival Health gauge, 3 live red-line progress bars, an adaptive zero-gap 6-layer defense matrix, live exposure & AI risk traffic-light filtering table, real-time Journal interception feed, and quick paper-mode `risk_overrides` tuning.
- **Live US Major Market Indices Strip**: Extended `Quote` (`prev_close`, `change_pct`, `net_change`), Schwab L1 live quotes (`$COMPX`, `$SPX`, `$DJI` with Yahoo Finance fallback `^IXIC`, `^GSPC`, `^DJI`), and 1s MTM service (`build_us_market_indices`) to display real-time **NASDAQ**, **S&P 500**, and **DOW 30** cards above US Equities Overview (hidden in Crypto domain), with click-through linkage to `QQQ` / `SPY` / `DIA` K-lines.
- **Global Compliance & Provenance Footer**: Added `#pqGlobalFooter` across all views showing live 2×2 non-truncated status badges (Trading Venue, Quote & K-Line Feed + Latency, AI Risk Gateway, PrismVault Security), MIT copyright notice, and bilingual financial risk disclaimer.
- **Full Material You (M3 Expressive) Dashboard Refactor**: Rebuilt all 6 legacy views (**Signals & Radar**, **Frontier Lab**, **Review & Logs** with grouped heartbeat timeline, **Crypto Trade/Quant**, and **Polymarket Prediction Markets**) with unified `.m3-hero-surface` cards, 16px rounded tables across the entire app, zero-gap `flex-wrap` Bento grids (`4+3` / `3+2`), full-pill buttons & prediction cards, unified `Live · Ready` (`实盘 · 已就绪`) vault status pill across all 8 languages, and complete English localization for backend prediction strategy tags (`[Deribit Surface]`, `[PrismMind Research]`, `[Crypto Strike]`, etc.).
- **Ollama Offline Fast-Fail & Status Self-Healing**: Distinguished local loopback refusal (`127.0.0.1:11434`), added batch-level fatal transport fast-fail and ordered error deduplication in `risk_filter.py`, exposed 60ms loopback reachability (`system.llm_reachable`, 3s TTL) in `status_builder.py`, and suppressed stale duplicate yellow warnings when Ollama is offline or switched off.

### 中文更新摘要（v0.12.0）
- **独立一级「风控中心（Risk Center）」前后端**：新增纯本机只读风控聚合引擎 `quant_system/dashboard/risk_overview.py`、`GET /api/risk/overview` 接口与 `risk_center.js` 模块，美股与加密双域顶栏永久置顶入口；提供 0–100 生存安全分环形仪表盘、3 条红线进度条、6 层防御矩阵（5 卡自动 3+2 满铺零空洞）、持仓敞口与 AI 红绿灯筛选表、Journal 风控拦截事件流及模拟盘快捷风控调校。
- **美股三大指数实时大盘条**：升级 `Quote` 与嘉信/Yahoo 实时行情管道及 `1s` 盯市服务，在美股总览顶部实时展示 **纳斯达克（NASDAQ）**、**标普 500（S&P 500）**、**道琼斯（DOW 30）** 点位与涨跌幅（点击联动 `QQQ` / `SPY` / `DIA` K 线，加密域自动隐藏）。
- **全站底部版权 · 法律风险 · 实时渠道页脚**：新增 `#pqGlobalFooter`，以 2×2 完整不截断铭牌实时展示当前接入交易渠道、行情与 K 线数据源、AI 网关及 PrismVault 安全底座，附 MIT 开源版权与双语法律风险免责声明。
- **全站 6 大旧页面 Material You (M3 Expressive) 真重构**：彻底重构美股「信号与雷达」「前沿实验室（4+3 满铺 Bento）」「复盘与日志（连续心跳自动折叠时间轴）」、加密「行情与交易 / 量化与风控」及「预测市场（全圆角卡片、胶囊按钮与后端中文前缀英文全覆盖）」；全站表格统一 16px 圆角、加密 3 操作按钮全语言紧贴编组，顶栏绿灯胶囊 8 语言统一升级为 **`实盘 · 已就绪` / `Live · Ready`**。
- **Ollama 本地离线精准诊断与报错自净**：精准识别本机 `127.0.0.1:11434` 拒连、首批传输熔断与错误保序去重，`status_builder.py` 增加 60ms 本机可达探测并自动清理存量 3 遍重复旧错。

---

## [v0.11.1] — 2026-12-08（前端现代 Web 升级 · 美股扩展时段 K 线修复 · 文档与安全口径对齐）

### English Highlights (v0.11.1 Patch)
- **US Equities Extended-Hours K-Line Fix**: Enabled extended-hours intraday bars (`need_extended_hours_data=True` on Schwab and `includePrePost=true` on Yahoo fallback when `us_session_mode != "regular"`), and upgraded the Independent Trading Terminal (`trading_terminal.js`) to roll live L1 ticks strictly by timestamp bucket (`bucketTs`) without overwriting historical bars or jumping back on tail merges, plus accurate Pre-Market / After-Hours / Overnight quote labels.
- **DESIGN.md & Modern Web Platform Upgrade**: Added `@google/design.md`-validated `DESIGN.md` (`0 errors / 0 warnings`), raised light-theme `--warn` (`#9a5b00`), `--teal` (`#0f766e`), and `--muted` (`#5b6370`) to WCAG 2.1 AA (`>= 4.5:1`), synchronized `<meta name="color-scheme">` with anti-FOUC boot sync & cross-tab `storage` events, migrated all 21 legacy JS patterns to `.toSorted()` / `.toReversed()` / `.findLast()` / `replaceChildren()`, eliminated all 11 `transition: all` rules, and added `content-visibility: auto`, `overscroll-behavior: contain`, `scrollbar-gutter: stable`, skip-link, `:focus-visible`, and `@media (forced-colors: active)`.
- **Dashboard UX Polish**: Expanded H19 Watchlist directly to full Top 20 without nested vertical scrolling, matched top collapsible bars (`.survival-card`) to full-pill rounded geometry, and fixed `toggleAboutUpdateConfig()` (`display: flex`) plus generous breathing spacing in the Software Update settings card.
- **Docs & Security Alignment**: Unified all 12 Markdown documents from `Argon2id` to the actual `scrypt(N=16384, r=8, p=1)` + `AES-256-GCM` / outer DPAPI & `PBKDF2-HMAC-SHA256` implementation, fixed all 7 broken relative links in `docs/PUBLIC_README_DRAFT.md`, and cross-referenced `GO_LIVE_RUNBOOK.md` (Crypto M3) with `LIVE_TRADING_MANUAL*.md` (US Equities & Polymarket).

### 中文更新摘要（v0.11.1 补丁版）
- **根治美股独立交易 K 线跳变 Bug**：为美股非 `regular` 时段的分钟级 K 线开启嘉信 `need_extended_hours_data=True` 与 Yahoo `includePrePost=true`；前端 `trading_terminal.js` 严格按当前报价时间桶滚动新建/更新实时柱，彻底消除历史旧柱被覆写及 `130.xx ↔ 133.xx` 来回跳变，并按时段精确区分「盘前 / 盘后 / 夜盘最新报价」。
- **前端设计与现代 Web 架构升级**：新增通过 `designmd lint` 0 error/0 warning 校验的 `DESIGN.md`；修复浅色模式 `--warn` / `--teal` / `--muted` 达标 WCAG AA `>= 4.5:1`；同步 `<meta name="color-scheme">` 与首屏防 FOUC；全量升级 21 处现代 JS API（`.toSorted()` / `.toReversed()` / `.findLast()` / `replaceChildren()`）；消灭全部 11 处 `transition: all` 并补齐 `content-visibility: auto`、`overscroll-behavior: contain`、`scrollbar-gutter: stable`、无障碍跳转与高对比度兜底。
- **核心交互细节打磨**：H19 月度选股清单默认全展 Top 20 并移除固定高度内部滚动；顶栏下方两条折叠横幅适配大胶囊圆角；修复软件更新高级配置面板 `display: block` 抹杀间距的问题并重塑宽松排版。
- **文档与代码一致性审计**：全仓 12 份文档 PrismVault KDF 统一对齐真实 `scrypt` / `PBKDF2-HMAC-SHA256` 实现，修复全部 7 处相对路径死链，对齐 `GO_LIVE_RUNBOOK.md` 与 `LIVE_TRADING_MANUAL*.md` 适用范围。

---

## [v0.11.0] — 2026-12-07（Lumen OS 1.0 · 8 语种全量本地化 · Pure-Math CTA v3 & 4 大实验室风控护城河）

### English Highlights (v0.11.0 · Lumen OS 1.0)
- **Evidence & Falsification Ledger (`pquant evidence`, `GET /evidence`, `GET /api/evidence/ledger`)**: Interactive zero-CDN ledger and deterministic vector overview card (`docs/assets/evidence_falsification_card.svg`) exposing all 35 pre-registered hypotheses (`0/35` survived), 7,977 logged trials, Bailey–López de Prado DSR decay (`99.5% -> 10.5%`), public vs. private reproducibility boundaries, and pinned Ed25519 keys.
- **English-First Core Docs**: Promoted English primary editions of `ARCHITECTURE.md` (with `ARCHITECTURE_ZH.md`) and `docs/CLAIMS.md` (with `docs/CLAIMS_ZH.md`) alongside an explicit Public vs. Private Reproducibility Matrix.
- **Pure-Math CTA × Alpha-X v3 & 4 Read-Only Lab Risk Valves**: Upgraded crypto engine to `low_friction_mtf_1h_v3_derivs` (`1h/4h/1d` soft MTF, geo-resilient `binance.vision` + Bybit/OKX Funding/OI failover, 12h rebalance throttle, Maker `0.02%`, `+1.80R` post-breakeven pyramiding) and wired 4 read-only math risk overlays (`quant_system/strategy/lab_risk_overlay.py`).
- **8-Language Web & CLI Localization + Lumen OS 1.0 UI**: Zero-reload switching across 8 languages (EN / ZH-CN / ZH-TW / JA / KO / DE / FR / ES) with 5 parity-tested locale JSON packs shipped in wheel builds, aurora glass themes, and hardened Polymarket Route A event cards.
- **US Equities 5×23 Extended-Hours Trading & Notification Center**: Added ET session-phase scheduling (`pre_market` 04:00–09:30, `regular` 09:30–16:00, `after_hours` 16:00–20:00, hard-blocked `maintenance` 20:00–21:00, `overnight` 21:00–04:00) with session-aware risk guardrails (limit-only outside RTH, auction-buffer entry pause, independent spread caps 35/50 bps, 0.75×/0.50× thin-liquidity entry scaling with unscaled protective exits, extra paper slippage & `session_phase` broker routing) and strict `YYYY-MM-DD.jsonl` daily journal filtering for the Notification Center.
- **Release & CI Hardening**: Added `pquant --version`, cleaned stale `README_EN.md` references, enforced UTF-8 console fallback on Windows, configured `pythonpath = ["."]` for bare `pytest`, and made clean-environment cross-platform tests hermetic across Ubuntu/Windows × Python 3.11/3.12 (**934 passed, 1 skipped, 14 deselected**).

### 核心策略、实验室护城河与预测市场硬化
- **Pure-Math CTA × Alpha-X v3**：加密主力引擎升级为 `low_friction_mtf_1h_v3_derivs`（`1h/4h/1d` 柔和多周期合成 + 免 451 `binance.vision` + Bybit V5 / OKX V5 真实 Funding & OI 自动容灾 + 12h 调仓节流 + `Maker 0.02%` 降费 + `+1.80R` 保本后赢家加仓）；修复回测止损记账口径、1s WS 资金费率竞态与 `atr_pcts` 单位问题。
- **4 大实验室纯数学风控阀门回流主引擎（`quant_system/strategy/lab_risk_overlay.py`）**：将 RMT 随机矩阵 × SPD Fisher-Rao 测地体制漂移阀（双市场共享）、十维数学流形危机预警阀（美股直连 `evolved_genome.json`）、OPRA 真实负 Gamma + SEC 8-K 个股避险阀（美股）以及 `PrismChronos` 贝叶斯强平级联雪崩反挡车拦截（加密）以严格因果、容错降级的只读阀门接回 `Pure-Math CTA` 主干。
- **预测市场（Polymarket Route A）硬化与事件主舞台**：根治过期组合套利事件循环刷单 Bug，新增多腿并发滑点/跛腿摩擦与定向/套利独立分账；封堵 `>72¢ / >65¢` 负偏度陷阱、上线跨支柱 `(标的, 到期周, 方向)` 与单标的总本金 6% 联合封顶；慢盘 LP 退档防毒流并增加 `≥2.5¢` 跳价熔断；预测市场首屏彻底切换为 **Route A 事件预测高清卡片矩阵**（支持直接买 YES/NO 与实时搜索）。
- **美股 5×23 全时段交易与通知中心日志隔离**：新增美东精细子时段调度（`quant_system/calendar.py`：`pre_market` 04:00–09:30、`regular` 09:30–16:00、`after_hours` 16:00–20:00、`maintenance` 20:00–21:00 清算黑窗硬拦截、`overnight` 21:00–04:00 与开/收盘竞价保护窗）；`risk/gate.py` 按时段强制非 RTH 仅限价单、独立点差熔断（默认盘前/后 `35 bps`、夜盘 `50 bps`）及新开仓仓位折减（默认 `0.75×` / `0.50×`，常规盘自动补齐至 `100%`，保护性止损平仓永不打折）；`paper_broker.py` 支持扩展/夜盘额外滑点摩擦并记录 `session_phase`，`live_broker.py` / `schwab_client.py` 与各券商适配器支持透传 `session_phase`；`engine/journal.py` 严格按 `YYYY-MM-DD.jsonl` 过滤交易日志防止非日审计文件污染通知中心；操作台与 8 语种同步支持 `us_session_mode`（`23h` / `extended` / `regular`）热切换，配套 `test_us_23h_session.py` 与 `test_notifications_and_journal.py`。
- **全仓 8 语种与 Lumen OS 1.0 视觉旗舰升级**：Web 看板与 CLI 全面支持 **8 语种零刷新切换**（简中 / 繁中 / EN / 日本語 / 한국어 / Deutsch / Français / Español，同步 8 份多语言 README 与 5 份外部语言包 JSON，均纳入 `pyproject.toml` wheel 打包）；新增 6 套动态流光背景可视化色板选择器、真毛玻璃通知中心、跨币种防串台固定工具栏 K 线、Lumen OS 1.0 原创光学 Logo 与「关于系统」面板。
- **全仓验证**：`ruff check --select F,E9` 全清、`scripts/check_module_contracts.py` 255 模块 / 839 边 / 0 违规、`scripts/frontend_audit.py` 906 DOM 键 / 0 缺失、`pquant release-audit` 0 阻断、全仓非慢速 Pytest **`934 passed, 1 skipped, 14 deselected`**。

### 社区与发布基础设施（Community & release infrastructure）
- 治理六件套：`GOVERNANCE.md`、`MAINTAINERS.md`、`CODE_OF_CONDUCT.md`、`CITATION.cff`、`ROADMAP.md`、`TRADEMARK.md`，以及 `docs/ORG_PROFILE_README.md`、`docs/LAUNCH_PLAYBOOK.md`、`docs/PUBLIC_README_DRAFT.md`（发布前占位符需人工替换）。
- 结构门禁：新增 `scripts/check_module_contracts.py`（AST 分层 import 检查，函数内 lazy import 合法；当前 248 模块 / 826 条模块级边 / 0 违规）与 `docs/MODULE_CONTRACTS.md`；新增 `quant_system/data/market_data.py` 门面并消除 29 处底层→上层倒流，不改变运行语义。
- 插件权限：`quant_system/harness/loader.py` 支持权限清单（market:read/write、secrets:read、fs:read/write、network、process、hooks:risk），用户目录插件默认最小权限且需显式 opt-in，新增 `pquant plugin audit` 与 `docs/PLUGIN_SECURITY.md`（诚实边界：仍是进程内执行，真沙箱在 v1.0.0 路线图）。
- 代码卫生：pyflakes F 类问题 176 项清零（F401/F541/F841/F811），保留并测试 re-export 门面；CI 新增强制 `ruff --select F` 与模块契约检查步骤。
- 发布自动化：新增 `.github/workflows/release.yml`（quality → build + Ed25519 签名 manifest → PyPI trusted publishing → GitHub Release，需仓库侧配置 PyPI Trusted Publisher 与签名 seed secret）；新增 `scripts/prepare_public_repo.py` 干净公开仓 seed（只导出 HEAD 跟踪文件，排除私有数据/模型/运行时，保留 `research/trials.csv` 公开证据、不复制 `.git`）与 6 个 hermetic 测试。
- 阶段验证（早期基建里程碑）：当时全量 `835 passed, 1 skipped, 14 deselected`（本版最终全量基线已增长至顶部 `934 passed, 1 skipped, 14 deselected`）；`ruff --select F`、模块契约、发布审计均通过。

### Init 式进程管理（M1，`pquant up` 重构）
- 新增 `quant_system/ops/init_supervisor.py`：本机 init 进程按角色拉起/轮询/重启/停止服务（看板、模拟盘），角色状态原子落盘到 `.runtime/quant_system/services.json`、pid 文件与日志分流到 `.runtime/quant_system/logs/<role>.log`。
- 能力：异常退出按既有 2s→4s→8s→16s→32s→60s 指数退避重启（`--no-restart` 关闭）、15s 周期健康探测（仅告警不误杀）、退出时统一 terminate→wait→kill 不残留孤儿；支持 attach 已存活角色；Windows 用 `GetExitCodeProcess == STILL_ACTIVE` 判活（避免把已退出但句柄未回收的进程当存活）。
- `pquant up` 现在走该 init 循环（UX 与参数保持兼容）；新增 `pquant service status|stop|logs --name <dashboard|paper>`，可在另一个终端查询/体面停止/查看日志。
- 测试：`tests/quant_system/test_init_supervisor.py` 7 个 hermetic 用例（启动/分类退出/退避重启/attach/状态停止/CLI JSON/默认角色参数），不联网、不依赖真实看板；模块契约同步为 249 模块 / 834 条边 / 0 违规。
- 诚实边界：这是本机单机进程监督，不是容器/权限隔离；插件仍进程内执行，真沙箱属于 M2（见 ROADMAP v1.0.0）。

### 插件沙箱与权限门禁（M2，进程隔离）
- 新增 `quant_system/harness/sandbox_worker.py`（子进程侧）与 `quant_system/harness/plugin_sandbox.py`（宿主侧）：插件在独立 worker 中加载执行，父进程按行分隔 JSON 协议调用；单次调用/启动均有超时，超时即杀 worker，崩溃以明确错误上报，主进程不受影响。
- 权限清单强制：运行时授权必须 ⊆ `plugin.json` 声明的权限（未知权限名直接拒绝）；宿主能力 `secrets.get`/`fs.read_text`/`network`/`process`/`fs:write` 均按清单校验；worker 内审计钩子拦截未授权文件/网络/子进程访问，并禁止 `ctypes`/`cffi`/`multiprocessing` 与白名单外的内核模块导入。
- 新增 `pquant plugin sandbox --path <dir> [--permissions a,b] [--method health|evaluate_risk|compute_signal] [--payload JSON] [--timeout s]`；退出码 0/1/2/3 表示成功/执行失败/参数错误/权限拒绝；worker 日志分流到 `.runtime/quant_system/sandbox_logs/<plugin_id>.log`。
- 内存上限：POSIX 支持 `RLIMIT_AS`（`SandboxLimits(memory_limit_mb=...)`），Windows 无等价原语，由超时/崩溃隔离兜底（`docs/SANDBOX.md` 如实披露）。
- 测试：`tests/quant_system/test_plugin_sandbox.py` 14 个 hermetic 用例（权限声明/正常调用/host_call 放行与拒绝/未授权 fs.write、network 被拦/`ctypes` 导入被拦/超时杀 worker/崩溃上报/CLI 契约）。
- 诚实边界：进程隔离 + 合作式审计钩子，不是操作系统级沙箱；插件签名/来源校验与容器级隔离属于 v1.0.0 路线图。

### 数据 onboarding（`pquant data` CLI）
- 新增 `pquant data init --demo`：零网络写入确定性演示数据（`source=offline_deterministic_benchmark`，合成行情、禁止实盘依据），让新装 Lumen OS 五实验室立即有数据可看。
- 新增 `pquant data sync`：经统一 K 线服务同步真实富微观数据入本机 DuckDB 仓，逐标的 20s 硬截止，网络不可达时返回清晰错误而不是挂死。
- 新增 `pquant data status`：查看数据仓覆盖（标的/根数/时间跨度/L1-L3 评级/来源）。
- 安全护栏：`init --demo` 默认跳过已有真实数据的标的（`--force` 才覆盖）、重复执行替换旧演示行不膨胀。
- 测试：`tests/quant_system/test_data_onboarding.py` 10 个用例（演示仓、幂等、真实数据保护、同步成功/失败/超时、CLI 契约）；本次未改动任何交易/风控逻辑。

### 实盘周期持仓对账（Alpha-X）
- 复用既有 `ExchangePositionReconciler`，在 `run_alpha_x_cycle` 实盘循环中按配置周期比对本地 FSM 账本与交易所 `account_summary` 持仓，识别幽灵仓位、孤儿仓位、方向不一致、数量漂移。
- 默认**关闭**（`crypto_reconcile_enabled=false`）；开启后默认每 30s 一次（下限 5s）、严重漂移自动触发 KILL_SWITCH 熔断，且**只告警不下单**，不回滚/不反向开仓。
- 新增配置：`crypto_reconcile_enabled`、`crypto_reconcile_interval_seconds`、`crypto_reconcile_kill_on_critical`（新增字段仅在 `runtime_config.from_dict/to_dict` 与设置白名单追加，未改既有默认行为）。

### Binance 私有 User-Data WS（默认关闭，只读）
- 新增 `quant_system/prism_core/realtime/binance_user_stream.py`：REST `listenKey` 生命周期（创建/保活 1500s/关闭）、WebSocket 握手与帧循环（复用 `ws_stream` 的帧编解码、Ping→Pong、断线指数退避重连）、`ORDER_TRADE_UPDATE`/`ACCOUNT_UPDATE` 实时解析为仓位/订单快照。
- 接入周期对账：新配置 `crypto_private_ws_enabled`（默认 false）与 `crypto_private_ws_stale_seconds`（默认 60s）；开启后对账优先使用新鲜的私有 WS 快照，过期/不可用自动回退 REST `account_summary`，并在报告标注 `exchange_source` 与 `private_ws_fresh`。
- 安全边界：只读、不下单；密钥仅在启用时按需从金库读取；流创建失败静默降级 REST；`reset_private_streams()` 仅供测试清理。
- 测试：`tests/quant_system/test_binance_user_stream.py` 6 例（假 REST/假 socket，无网络）+ `tests/quant_system/test_private_ws_reconcile.py` 6 例（快照优先/过期回退/未启用不建流/冲突报告/清理）；未改动交易/风控逻辑。
- 新增 `quant_system/prism_core/alpha_x/live_reconcile.py`（纯函数、可单测）与 `tests/quant_system/test_live_reconcile.py` 13 个用例（配对/幽灵/孤儿/方向/数量漂移/熔断/节流/配置往返）。
- 测试：定向 13 passed；相关 settings/venue 测试 22 passed；未改动下单与风控核心逻辑（仅新增对账读取路径，配置关闭时零新增行为）。

### `pquant up` 常驻监督（看板可靠性）
- `pquant up` 改为监督循环：看板子进程异常退出时按 2s→4s→8s→16s→32s→60s 指数退避自动重启（默认最多 6 次，`--no-restart` 可关闭），并对 `/api/status` 做 15s 周期健康检查（连续 3 次失败打印告警，仅告警不重启，避免端口抖动误杀）。
- Ctrl+C / 模拟盘正常退出时，统一 `terminate → wait(5s) → kill` 通知看板子进程，不残留孤儿进程；模拟盘重复实例被拒绝（exit 2）时正常退出。
- 新增 `quant_system/ops/supervisor.py`（纯函数：退避/重启判定/回环探测，强制绕过系统代理）与 `tests/quant_system/test_up_supervisor.py` 5 个用例；`pquant up --help` 新增 `--no-restart`。
- 验证：定向 5 passed；`pquant up --port 8799 --no-open` 实测拉起看板、paper 重复实例拒绝退出、无孤儿进程残留。

### 性能：纯 NumPy 向量化 + 可选 numba HMM 加速（3k 根回测 9.69s → 1.56s）
- `orderflow_features` 的滚动均值/总体标准差/归一化香农熵由逐窗口 Python 循环改为前缀和 + `sliding_window_view` + 桶索引累加；真实 BTCUSDT 15m 数据上 33 个特征字段与旧实现**逐位一致**（max abs diff = 0.0），单标的特征提取 0.278s → 0.015s（约 18.5×）。
- HMM Baum-Welch 的前向/后向/Xi/Viterbi 循环改为可选 numba `njit` 内核（`cache=True`，首次运行编译一次后落盘缓存），未安装 numba 时自动回退纯 NumPy；Viterbi 状态标签逐位一致，gamma/参数误差 ≤ 1e-7，log-likelihood 误差 ≤ 1e-6。
- 安装方式：`pip install -e ".[accel-cpu]"`（可选，不装也能跑，只是慢一些）；CI 默认不装 numba，走纯 NumPy 路径。
- 实测（本机 CPU）：3,000 根 × 12 标的纯数学 CTA 回测 **9.69s → 1.56s（约 6.2×）**；HMM 拟合 1.15s → 0.037s（热启动），单次 CLI 回测端到端约 3.3s（含 Python 进程启动与 numba 缓存加载；纯回测 pipeline 约 1.6s）。
- 新增 `tests/quant_system/test_hmm_accel.py`（加速路径与纯 NumPy 兜底等价性、惰性加载）；未改动任何交易/风控语义与输出口径。

### 前端可维护性：只读审计 + 架构文档（不拆分运行时 JS）
- 新增 `scripts/frontend_audit.py`：审计 dashboard 6 个 JS 的体量/行数/顶层函数数、`index.html` 翻译键完整性（881 个 DOM 键全部能在 `zh-CN` 字典中找到定义）、实际加载顺序与体积预算；只读，不修改任何运行时资源。
- 新增 `docs/FRONTEND.md`：文件职责与加载顺序、i18n/emoji/`window` 兼容等硬性约定、拆分 `app_panels.js` 所需 AST 前提与兼容迁移策略、审计脚本用法。
- CI 新增 “Frontend maintainability audit (read-only)” 步骤；新增 `tests/quant_system/test_frontend_audit.py` 4 个契约测试（文件清单/加载顺序、翻译键完整、体积预算、文档覆盖）。
- 说明：本轮不搬移运行时 JS（无可靠 JS AST 时不冒险拆分），维护性先落到“可量化 + 可回归 + 写清约定”。

### 回测加速：批量数据读取 + 轻量模式 + 结果缓存
- `quant_system/research_os/data_warehouse.py` 新增 `load_rich_bars_many()`（单 DuckDB 连接批量读取），`resolve_universe_panel` 改批量路径；12 标的 × 3000 根 CTA 回测 1.44s → 1.0s（`--fast`），缓存命中约 1ms（冷启动 1.0–1.5s）。
- `pquant backtest --fast` 跳过 BTC/非 BTC 对照子回测，报告标注 `fast_mode` 与 `skipped`；主指标（IS/OOS/DSR/WF）与完整模式逐位一致（测试锁定）。
- 新增 `quant_system/backtest/cta_cache.py`：缓存 key 含 9 个源文件指纹 + warehouse 指纹，源码或数据变化自动失效；`PRISMQUANT_BACKTEST_CACHE=0` 禁用；CLI 默认启用、程序化 API 默认关闭（避免测试被旧缓存污染）。
- 测试：`tests/quant_system/test_backtest_speedups.py` 5 用例（批量读取等价、缓存命中/失效/损坏重算、fast 模式等价、runner 透传）；`quant_system/backtest` 目录体量守卫上限 4→5（新增独立缓存模块）。

### 执行真实性：队列感知撮合不再“击穿即全额成交”
- `queue_sim_engine.on_bar_fill_check` 触价判定改相对容差（`max(1e-12, limit*1e-9)`）；击穿成交额受**可用主动流量封顶**，部分成交保持 PARTIAL 等待后续流量；击穿但零主动流量记为 `BAR_BREACH_HOLD_NO_FLOW` 保守不成交；`on_trade_flow` 同步容差。
- 新增 `summarize_fill_events()`：成交笔数/成交名义额/按成交额加权逆向选择 bps/队列阻塞次数/零流量持有次数，供回测报告与看板展示。
- 新增 `docs/EXECUTION_REALISM.md`（明确未建模项：逐档深度、撤单竞争、网络延迟、最小手数；CTA 回测尚未接入队列模型）；新增 `tests/quant_system/test_queue_realism.py` 5 用例，更新 kernel 测试为“按流量封顶”语义。

### 宣称校准与证据表
- 新增 `docs/CLAIMS.md`：把性能、正确性、安全、实盘能力、研究结论的关键数字逐条对应到代码路径、测试与复现命令，并写明边界。
- 清理过度表述：Chronos“零拷贝 0.90M eps”→“64B 定长 WAL，本机实测约 3.8M 写入 / 12.7M 校验 eps”；“100% 开源”→“工程代码开源（不含私有资产）”；README_EN “100% deterministic” 补“同数据同参数”前提；ARCHITECTURE 的 CSP 说明同步行情 WebSocket 白名单。
- README / README_EN 文档索引加入 CLAIMS 与 EXECUTION_REALISM 链接。

### 扩展性验证与 CI 加固
- 新增 `scripts/scalability_bench.py`：合成面板（无需 DuckDB/网络）贯穿纯数学 CTA pipeline，输出标的数、K 线根数、耗时、Python 峰值分配与引擎版本，支持 JSON；实测 24×400≈0.5s、120×1200≈16s、200×1500≈40s、峰值约 114MB（数字随硬件变化，见 docs/CLAIMS.md）。
- 新增 `tests/quant_system/test_scalability_smoke.py`：32 标的×320 根 pipeline 冒烟 + bench 脚本 JSON 契约，防止大面板路径回归。
- `pquant kernel-bench --json` 新增 `pulse_kernel.queue_fill_metrics`（成交笔数/成交名义额/按成交额加权逆向选择 bps/队列阻塞次数/零流量持有次数），把执行真实性指标化落到 CLI 输出。
- CI 加固：workflow 增加 `permissions: contents: read` 与 job `timeout-minutes: 45`；ruff 门禁加入 W6；新增 release hygiene audit（`pquant release-audit --json`，防私有数据/密钥/指纹误提交）与扩展性冒烟步骤。

### 上线门禁与纸交易 soak（M3）
- 新增 `quant_system/ops/soak.py` 与 `pquant soak collect|status`：每天写一条可审计证据到 `.runtime/quant_system/soak/YYYY-MM-DD.json`（权益/持仓/成交数/回撤/kill 事件/对账漂移），从纸交易账本或 JSON 快照收集；同一天重复收集覆盖而不是追加。
- 新增 `quant_system/ops/go_live.py` 与 `pquant go-live check`：阻断项=交易所凭据（binance/bybit/okx）、人工确认时间、资金上限 ≤100 USD、回撤熔断 ≤20%、周期对账开启且间隔 ≤60s、KILL_SWITCH 演练、≥30 天 soak 证据；通过后写证据快照 `.runtime/quant_system/go_live_evidence/YYYY-MM-DD.json`（含配置 SHA256）。
- 新增 `docs/GO_LIVE_RUNBOOK.md`：上线前检查、每日运维、告警与回滚、证据留存；明确“不自动切 live、不替用户保管提币权限”。
- 新增 `tests/quant_system/test_go_live_and_soak.py` 10 个 hermetic 用例；未改动交易/风控语义，默认仍是 paper。

---

## [v0.10.0] — 2026-12-06（首个公开版本 / First Public Release）

> 本条目即首个公开发布版本。相对 2026-12-03 内部里程碑的全部增量与发布前加固均并入此条目；本地内部 tag 已在发布提交上重建为 `v0.10.0`，`pyproject.toml` 与运行时版本号保持 `0.10.0` 不变。

### Highlights / 核心发布亮点

#### 1. Trading Terminal & 11-Venue Cost Model（自托管交易终端与 11 渠道成本模型）
- 新增 Trading Terminal：多周期 K 线、实时盘口/成交、下单票据、账本与风控卡，多标签隔离（`?venue=schwab` / `?venue=binance`）。
- 券商/交易所矩阵扩到 11 家：Schwab / IBKR / Alpaca / Tradier + Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid，配套加权成本模型（滑点 / 手续费 / 融券）。
- **行情口径诚实化**：加密盘口为币安公开 WS（depth10 + aggTrade），美股为 Yahoo/券商 L1 代理并明示 `feed_source` 与休市状态，不冒充 NBBO；`offline`/`fallback` 行情源下实盘下单返回 `409 QUOTE_SOURCE_UNTRUSTED`。
- 实盘四重门禁：`KILL_SWITCH` + PrismVault + 单笔上限 + 手输标的确认；Gate/KuCoin 在交易所侧止损落地前硬拒绝实盘建仓；Bitget 实盘解锁因无法远程核验提币权限默认阻断。

#### 2. Lumen OS Research Workbench（本地优先研究工作站）
- DuckDB L2/L3 富数据仓（12 美股 + 7×24 加密），Overview / Features / Factor Lab / Regime / Strategy 五实验室。
- Factor Lab：AST 沙盒、0–100 因子罗盘、多因子存档；保存的因子指标显式标注 `client_reported` / `unverified` 并做数值钳制与白名单校验。
- 研究纪律保持硬门：80/20 PIT 锁、6 道统计门槛、DSR、Trial 台账；**合成数据不再参与冠军晋级**，Chronos 合成压力测试在 UI/CLI/文档中显式标注“非真实 OOS”。

#### 3. Agent / Plugin / Compute
- 新增标准 MCP stdio JSON-RPC 2.0 服务器、7 个主流 AI Coding Agent 配置一键导出与通用 `SKILL.md`；MCP 工具按 Tier 分层（Tier-0 只读）。
- 插件 Harness 微内核 + CPU/GPU 算力节流；**用户目录 `.prismquant/plugins` 默认不扫描**，需 `PRISMQUANT_TRUST_USER_PLUGINS=1` 显式授权。
- 云端同机房执行器仅发布部署模板（daemon 未随包发布，默认关闭），相关配置推送/远程停止接口在未启用时返回 400。

#### 4. PrismCore（纯数学 CTA × Alpha-X v2）
- 纯数学 CTA 加密轨（PCM-CTA）+ Alpha-X v2 状态机；私有 userDataStream 与周期性对账以“未接线”脚手架形式发布并在已知未完成项中如实披露。
- PrismChronos 64B 零拷贝 HLC WAL、Hawkes 毒单防护、合成行情多引擎消融（明确标注合成行情，非真实历史 OOS）。

#### 5. Security & Correctness Hardening（安全与正确性）
- **发布签名**：新增 Ed25519 发布清单（canonical JSON + 产物 SHA-256 + `git_sha`）；`pquant verify-release` 纯 Python（RFC 8032）校验，空信任锚即拒绝；配套离线签名脚本与 `docs/RELEASE_SIGNING.md`。
- 更新器：仅从显式配置的 `owner/repo` 以 https 拉取（拒绝本机 `git origin`/`inferred_repo`），保持 `--ff-only` 与脏工作区硬拦截。
- `/api/test-venue` 自定义网关必须携带完整临时凭据，杜绝用金库密钥对任意 host 签名外发；`LIVE_TRADING_SECRET_KEYS` 覆盖全部 11 所。
- `api_scope_auditor` 对无法远程核验提币权限的渠道实盘解锁直接 403；CSP 放行币安公开 WS 域名；research 请求体上限 1 MiB；leverage-audit 网络拉取 2.5s deadline。
- 修复：Bybit 私有 WS 缺失 `orderStatus` 不再默认为 FILLED；未知渠道显式抛错而非回退 Binance；11 处 i18n `data-i18n-title`/placeholder 补全并新增键。

#### 6. Quality Gates（质量门）
- `pytest` 762 passed / 1 skipped；`ruff check . --select E9,F63,F7,F82` 全过；`python -m build` wheel 卫生检查通过；`examples/quickstart_demo.py` 通过。
- 新增 `test_release_hardening_round5/round6`、`test_release_manifest` 与 `test_cta_backtest_hardening` 回归，README/SECURITY 的“已知未完成项”与代码状态保持一致。

#### 7. Release Hygiene & Network Diagnostics（发布卫生与网络自检）
- `pquant release-audit`：发布前脱敏审计（仓库跟踪文件 + wheel），拦截专有行情/特征数据、模型权重、训练记录、策略/模型指纹与密钥材料，对公开覆盖证据（`coverage_summary*.json`/`spots.json` 等）降级为人工确认；`--json` 可接 CI，block 项非零退出。
- `pquant channel-doctor`：嘉信 / 币安 REST+WS / Yahoo / Bybit / OKX 逐条直连与代理双路探测，输出 `direct_only` / `proxy_required` / `proxy_geo_blocked`（451）等判定与建议，定位“代理一关就连不上”。
- 按域名代理分流：`PRISMQUANT_PROXY_RULES` 环境变量或 `.runtime/proxy_rules.json`（如 `api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy`），REST 与私有/公开 WS 共用同一路由；规则为空时行为与旧版一致。
- 新增 `test_proxy_router` / `test_channel_doctor` / `test_release_audit` 回归。

#### 8. Fast Backtest Finish（快速回测链路收尾）
- 完成此前只落盘、未验证的快速回测链路验收：`pquant backtest --mode cta` 端到端可跑（DuckDB 富数据仓 → 纯数学 CTA → Stage A 向量化粗筛 / Stage B 高保真 → OOS 审计）。
- 修正统计口径：日频校准夏普的 DSR 独立观测数改用样本天数（旧实现 `sample_days * 4` 系统性虚增置信度）；OOS 闸门加入样本量硬门槛（≥ 20 天且非短窗口），不足时明确“仅作观察（禁止实盘）”；Walk-Forward 仅在样本外区域足够时启用，否则显式标注“全样本回放、非严格 Walk-Forward”。
- 研究 HTTP 端点的实时行情回退加入硬截止（默认 6s，`PRISMQUANT_RESEARCH_NET_DEADLINE_S` 可调）：半死代理/网络黑洞不再把研究端点挂死，超时自动降级离线合成数据并显式标注来源。
- 新增 `test_cta_backtest_hardening` 回归：校准夏普（UTC 日重采样/短窗口警告/无时间戳分块）、DSR 单调性、因果 HMM 无前视、OOS 样本量闸门、CTA CLI runner 组装与落盘、网络回退硬截止。

---

## [v0.10.0-internal] — 2026-12-03（内部里程碑，未公开发布）

> 该里程碑未推送、未公开发布；其内容已随上方 `v0.10.0` 首个公开版本一并发布，保留本节仅用于研发历史审计。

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
- Verified **760+ Pytest suite passing** (current: 762 passed / 1 skipped) with zero hardcoded secrets.
