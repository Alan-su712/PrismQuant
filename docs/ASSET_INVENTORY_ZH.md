# PrismQuant v0.30.1 — 资产与模块盘点

> [<- 返回首页](../README_ZH_CN.md) | [English](ASSET_INVENTORY.md) · **简体中文**  
> 关联文档：[快速开始指南](QUICK_START_ZH.md) · [新手量化知识科普手册](QUANT_BEGINNER_GUIDE.md) · [AI Agent 与 MCP 接入指南](AGENT_INTEGRATION_ZH.md) · [数据说明与 PIT 边界](DATA_SPECIFICATION_ZH.md) · [系统架构](../ARCHITECTURE_ZH.md) · [声明与证据账本](CLAIMS_ZH.md)

本文档系统盘点 **PrismQuant v0.30.1** 随仓库交付的后端模块、前端资产、命令行子命令、交易渠道客户端、安全底座与质量验收资产。所有数量、路径、命令与边界均直接核验自真实源码与只读审计脚本。

---

## 1. 版本与发行包概览

| 维度 | 真实核验值 | 核验来源 |
| --- | --- | --- |
| **当前版本** | `0.30.1` | [`pyproject.toml`](../pyproject.toml) / `pquant --version` |
| **PyPI 包名** | `prismquant-os` | [`pyproject.toml`](../pyproject.toml) |
| **CLI 入口命令** | `pquant`、`prismquant`（入口 `quant_system.__main__:main`） | [`pyproject.toml`](../pyproject.toml) |
| **运行环境要求** | Python `>= 3.11`（CI 覆盖 Ubuntu & Windows × Python 3.11 / 3.12） | [`pyproject.toml`](../pyproject.toml) |
| **开源协议** | **Apache License 2.0** | [`LICENSE`](../LICENSE) |
| **后端 Python 子包** | `quant_system/` 下 **25** 个子包 / **197** 个受控模块（647 条模块级依赖边，**0** 违规） | `python scripts/check_module_contracts.py` |
| **前端 JS 模块** | **9** 个零构建有序加载 JS（总计 `1,370,347 B`）+ **5** 个外语语言包（**8** 语种，**880** 个 DOM i18n 键，**0** 缺失） | `python scripts/frontend_audit.py` |
| **CLI 子命令** | **38** 条顶层子命令（按 6 大功能域分组，含 10 客户端 MCP 一键导出 `pquant agent init`） | `quant_system/__main__.py` |
| **券商/交易所客户端** | `venues/` 下 **11** 家美股/加密客户端（含统一 `venues/perps/`）+ **Polymarket CLOB Route A**（`prediction/`） | `quant_system/venues/factory.py`, `quant_system/runtime_config.py` |
| **自动化回归测试** | **698** 项默认离线回归测试（分布于 `118` 个测试文件；仓库全量 Python 共 `125,422` 行） | `pytest tests --collect-only -q` |

---

## 2. 后端资产：25 个 Python 子包与 197 个受控模块

PrismQuant 通过 [`scripts/check_module_contracts.py`](../scripts/check_module_contracts.py) 在 CI 中强制执行 6 层单向模块依赖契约（详见 [`docs/MODULE_CONTRACTS.md`](MODULE_CONTRACTS.md)）：

- **L1 底座层**：`data`、`security`、`broker`、`crypto_derivs`、`venues`
- **L2 能力层**：`net`、`ops`、`prism_core`、`research_os`
- **L3 组合层**：`backtest`
- **L4 交互层**：`harness`、`trading_terminal`
- **L5 代理层**：`agent_bridge`
- **L6 终端层**：`dashboard`

任何模块禁止 import `quant_system.__main__`；低层反向引用高层模块将在 CI 中直接失败（仅允许有明确理由的登记例外或函数内懒加载）。

### 25 个子包完整清单

| 子包（`quant_system/`） | 模块数（`.py`） | 分层 / 领域 | 代表文件与核心职责 |
| --- | ---: | --- | --- |
| `agent_bridge` | 4 | L5 · 代理层 | `mcp_server.py`, `proposal_queue.py`, `skill_exporter.py` — MCP stdio JSON-RPC 2.0 服务、Tier-0/1/2 权限分级、11 大本地 AI Agent 配置导出 |
| `altdata` | 2 | 另类数据 | `sec_8k_reader.py` — SEC EDGAR 8-K 重大公告只读抓取 |
| `backtest` | 3 | L3 · 组合层 | `runner.py`, `cta_cache.py` — 纯数学 CTA 回测引擎、源码+数据仓指纹缓存 |
| `broker` | 6 | L1 · 底座层 | `base.py`, `paper_broker.py`, `live_broker.py`, `schwab_client.py`, `schwab_oauth.py` — 模拟/实盘经纪商抽象、嘉信 OAuth2 7 天令牌健康监控 |
| `cli` | 5 | CLI 交互层 | `console.py`, `config_cmds.py`, `telemetry_cmds.py`, `i18n.py` — 开发者交互式定量 REPL / 实时 TUI Mixin 与本地化 |
| `cloud` | 3 | 网络 / 运维 | `net_bench.py`, `remote_sync.py` — 交易所 WebSocket TCP/TLS RTT 测速与机房选址建议 |
| `compute` | 3 | 硬件加速 | `accel_ops.py`, `budget_governor.py` — 可选 CPU（Numba）/ GPU（CuPy）加速与内存/算力节流阀 |
| `crypto_derivs` | 4 | L1 · 底座层 | `futures_paper_broker.py`, `futures_risk_guard.py`, `omni_scanner.py` — 7x24 加密永续合约沙盒账本、7 道保命锁与蒙特卡洛杠杆爆仓审计 |
| `dashboard` | 13 | L6 · 终端层 | `server.py`, `auth.py`, `risk_overview.py`, `kline_service.py`, `routes_research_os.py`, `routes_prediction_lab.py`, `routes_agent_harness.py`, `autopilot_orchestrator.py` — 本地 HTTP/SSE 服务、可选本地管理员认证（`/api/auth/*`）与引导向导（`/api/onboarding/complete`）、3×2 六层风控中心、1s 盯市、研究台与 16 项调度中心路由 |
| `data` | 4 | L1 · 底座层 | `bars.py`, `market_data.py`, `pit_guard.py` — 统一 OHLCV `Bar` / `Quote` 结构、多源行情拉取与 `<= 2024-12-31` 点时守卫 |
| `engine` | 8 | 运行时引擎 | `runner.py`, `runner_support.py`, `strategy_executors.py`, `journal.py`, `event_index.py`, `paper_validation.py`, `evolution_report.py` — 主循环调度、并行伴生、每日 JSONL 日志、SQLite WAL 索引、90 天模拟盘验收 |
| `harness` | 6 | L4 · 交互层 | `protocols.py`, `registry.py`, `loader.py`, `plugin_sandbox.py`, `sandbox_worker.py` — 微内核插件注册表、权限审计与子进程隔离沙箱 |
| `llm` | 5 | AI 网关 | `provider_gateway.py`, `deepseek_client.py`, `news.py`, `risk_filter.py` — 可选云端/Ollama 大模型路由、实时新闻抓取、AI 风险红绿灯（含断连快失败回退） |
| `net` | 3 | L2 · 能力层 | `proxy_router.py`, `channel_doctor.py` — 域名级直连/代理分流路由与渠道连通性自检 |
| `ops` | 5 | L2 · 能力层 | `init_supervisor.py`, `supervisor.py`, `soak.py`, `go_live.py` — 进程守护（`pquant up` / `service`）、模拟盘 soak 证据采集与实盘上线门禁 |
| `options` | 6 | 期权与波动率 | `schwab_chain.py`, `pricing.py`, `cboe_vol.py`, `live_vol_signal.py`, `paper_options.py` — 期权链快照、IV 曲面、VIX 期限结构与限定风险价差模拟 |
| `prediction` | 15 | 预测市场 | `clob_live_executor.py`, `auto_runner.py`, `calibration_engine.py`, `combinatorial_arb.py`, `crypto_short_pricer.py`, `binance_prediction_client.py` — Polymarket CLOB Route A 慢盘 LP 做市、Deribit 期权曲面定价与概率校准 |
| `prism_core` | 15 | L2 · 执行内核 | `alpha_x/`（`crypto_runner.py`, `execution_fsm.py`, `feature_bus.py`, `live_reconcile.py`, `pure_math_cta_crypto.py`, `queue_sim.py`, `regime_router.py`）、`realtime/`（`ws_stream.py`, `mtm_service.py`, `reconciler.py`） — 加密凸性执行、队列撮合与 RFC 6455 WS |
| `research_os` | 18 | L2 · 研究台 | `data_warehouse.py`, `onboarding.py`, `ai_central_dispatcher.py`, `orderflow_features.py`, `footprint_engine.py`, `factor_lab.py`, `two_stage_sim.py`, `hmm_regime.py`, `cross_sectional.py`, `cta_engine.py`, `shadow_paper_bridge.py`, `evidence_ledger.py`, `overfit_metrics.py`, `service.py` — DuckDB 富数据仓、AI 研究中央调度器、33 维特征、四维因子实验室、自定义区间与加速两阶段 Stage A/B 回测、因果 HMM、DSR/高原校验与 0/35 证伪账本 |
| `risk` | 2 | 风控闸门 | `gate.py` — 事前 Fail-Closed 硬风控（止损、单日熔断、点差/报价新鲜度/胖手指拦截、美股 5x23 时段缩放） |
| `security` | 8 | L1 · 安全底座 | `sovereign_vault.py`, `audit_chain.py`, `totp_qr.py`, `api_scope_auditor.py`, `host_sentinel.py`, `release_manifest.py`, `release_audit.py` — PrismVault 加密金库、HMAC 审计链、TOTP、API 权限审计、Ed25519 发布签名与脱敏审计 |
| `strategy` | 18 | 策略库 | `registry.py`, `baa_canary.py`, `core_satellite_etf.py`, `causal_leader_80_20.py`, `alpha_stock_swing.py`, `intraday_pulse.py`, `lab_risk_overlay.py`, `dynamic_universe.py` — 策略注册表、美股/ETF 组合策略、1s 日内脉冲与 4 道只读纯数学风控阀门 |
| `tools` | 2 | 工具模块 | `connect_schwab.py` — 嘉信 OAuth2 交互式授权工具 |
| `trading_terminal` | 2 | L4 · 交易终端 | `service.py` — 独立交易终端下单服务、Schwab 23H 扩展时段实时报价合并、会话级一键极速实盘下单（`fast_order: true` 审计 + 4 层硬门禁）、实时盘口/报价聚合与渠道隔离 |
| `venues` | 22 | L1 · 交易通道 | `base.py`, `factory.py`, `crypto_protocol.py`, `schwab_venue.py`, `ibkr_client.py`, `alpaca_client.py`, `tradier_client.py`, `binance_client.py`, `bybit_client.py`, `okx_client.py`, `perps/{binance_perp,bybit_perp,okx_perp,alt_perps,registry}.py` — 统一券商/交易所工厂与收敛后的多所永续适配器 |
| **合计** | **197** | **25 个子包** | 经 `scripts/check_module_contracts.py` 实测通过（`197 modules · 647 module-level edges · 0 violations`） |

### 协同顶层目录与内置科普手册资产

- `docs/QUANT_BEGINNER_GUIDE.md`：内置《PrismQuant 新手量化知识科普手册》（同步内嵌于网页看板 **设置 → 手册与指南 → 新手量化知识科普手册**），面向新手讲解 0 API 沙盒 vs 券商实盘模式、截面与时序分析、盘口/Footprint/OFI 数据、因子 `RankIC`/`ICIR`/`t` 值/半衰期、CTA 策略预设与六层风控。

- `research/`：公开科研证伪登记台账（`trials.csv` 含 7,977 条实验记录、`trial_counter.txt` 与预登记模板）。
- `scripts/`：CI 门禁与运维脚本（`check_module_contracts.py`、`frontend_audit.py`、`sign_release_manifest.py`、`release_audit.py`、`scalability_bench.py`、`ui_layout_regression.py`）。
- `examples/`：零密钥即跑示例（[`examples/quickstart_demo.py`](../examples/quickstart_demo.py) 与 `PrismQuant_Math_and_PIT_Quickstart.ipynb`）。
- `plugins/`：随仓库审计的官方示例插件。
- `deploy/`：容器化与部署模板（`Dockerfile`、`docker-compose.yml`、`deploy/cloud-executor/`）。

---

## 3. 前端资产：零构建模块化 Web 终端（9 个 JS）

Web 监控看板（`quant_system/dashboard/`）采用**零 npm 构建、零外部 CDN 依赖**架构，所有资源由 `quant_system/dashboard/server.py` 本地托管，并由 [`scripts/frontend_audit.py`](../scripts/frontend_audit.py) 执行体积与翻译键门禁审计（详见 [`docs/FRONTEND.md`](FRONTEND.md)）。

### 9 个 JS 模块的固定加载顺序

`index.html`（`305 KB`）与 `styles.css`（`388 KB`）按以下严格依赖顺序加载 9 个 JS 模块：

| 加载顺序 | 文件（`quant_system/dashboard/`) | 体积 | 行数 | 核心职责 |
| :---: | --- | ---: | ---: | --- |
| 1 | `i18n.js` | 300 KB（`307,488 B`） | 3,586 | 8 语种本地化核心字典（`zh-CN` / `zh-TW` / `en` / `ja` / `ko` / `de` / `fr` / `es`）、`t()`、`tFmt()` 与 DOM 绑定器 |
| 2 | `kline_chart.js` | 60 KB（`61,083 B`） | 1,510 | 原生 Canvas K 线图渲染、指标叠加与十字光标交互 |
| 3 | `research_os.js` | 219 KB（`224,194 B`） | 4,119 | Lumen OS 研究台 6 步流水线、2×6 12-KPI 遥测带、自定义日期区间与加速两阶段 Stage A/B 快速回测、4 维因子诊断、HMM 体制、CTA 与影跑晋升 |
| 4 | `trading_terminal.js` | 94 KB（`96,678 B`） | 2,414 | 独立交易终端下单面板、会话级一键极速实盘下单开关、实时盘口/报价流、Schwab 23H 扩展时段实时行情、单调报价时间戳防跳变与渠道切换 |
| 5 | `risk_center.js` | 46 KB（`47,216 B`） | 910 | 独立一级 3×2 全对称 6 层风控中心（全市场 / 美股现货 / 加密合约三域齐备）、0–100 生存仪表盘、全宽敞口矩阵与实时拦截审计流 |
| 6 | `app_core.js` | 159 KB（`162,976 B`） | 3,130 | 全局状态、SSE 增量同步、API 封装、顶栏与一键锁屏、毛玻璃通知中心、双 UI 设计风格切换（`material` M3 Expressive ↔ `classic` Aurora Glass）、双主题与语言切换 |
| 7 | `settings_extras.js` | 56 KB（`57,621 B`） | 1,219 | 10 客户端 Agent Hub、56 项开发者参数中心、交易所延迟测速、GitHub 更新与设置即时搜索 |
| 8 | `app_panels.js` | 382 KB（`391,459 B`） | 7,272 | 核心业务面板（总览、设置抽屉、CTA 策略库指南与核心参数面板、内置新手量化知识科普手册、美股/加密模拟盘、预测市场、16 项全自动调度中心） |
| 9 | `onboarding.js` | 21 KB（`21,632 B`） | 490 | 首次启动 5 步交互式引导向导（0 API 沙盒 vs 券商实盘接入、可选管理员账户、券商/AI 网关、首个 CTA 策略、新手量化科普手册）与本地登录锁屏 |
| **合计** | **9 个模块化 JS** | **1,370,347 B（约 1.31 MiB）** | **24,650** | `frontend_audit.py` 实测：**880** 个 DOM i18n 键、**0** 未定义、**0** 预算告警 |

### 8 语种资源包、认证路由与现代 Web 传输能力

- **8 语种与双 UI 设计风格零刷新切换**：`zh-CN` 与 `en` 内置在 `i18n.js`（`zh-TW` 通过 `toZhTW()` 实时转换），配合 `quant_system/dashboard/locales/` 下 5 个结构对齐的 JSON 语言包（`de.json`、`es.json`、`fr.json`、`ja.json`、`ko.json`）。**设置 → 常规与外观** 支持在 **Android 16 Material You（M3 Expressive）**（默认）与 **Classic Aurora Glass** 之间零刷新切换并通过 `localStorage` 跨标签页持久化。
- **可选本地管理员认证与引导路由**：`GET /api/auth/status`、`POST /api/auth/setup`、`POST /api/auth/login`、`POST /api/auth/logout` 及 `POST /api/onboarding/complete` 驱动本机默认免登录/一键开启的登录锁屏（`quant_system/dashboard/auth.py`）与 5 步首次引导向导状态。
- **自动 `?v=<hash>` 防缓存**：`server.py` 在输出 `index.html` 时按文件 `(mtime_ns, size)` 自动为 `/static/*.css` 与 `/static/*.js` 追加版本哈希，修改即刷新生效，无需强刷缓存。
- **内存预压缩 `gzip` 与 `ETag` 304 协商**：`>= 512 B` 的静态资源在内存按 level 5 预压缩一次（平均约 `3.7x` 传输体积缩减），并结合弱 `ETag`（`W/"<digest>"`）返回 `304 Not Modified`。
- **统一 SSE 事件流**：`GET /api/stream/events` 通过 Server-Sent Events 低开销推送引擎心跳、风控告警计数、嘉信令牌健康态与盯市更新戳。
- **独立证伪账本路由**：`GET /evidence` 直接输出零 CDN 依赖的交互式 `0/35` 证伪账本（JSON 接口为 `GET /api/evidence/ledger`）。
- **浏览器纵深防护**：严格 CSP 锁定 `connect-src` 仅允许 `'self'` 与白名单交易所公共 WebSocket；写接口强制校验 `Host` / `Origin` 与进程级 CSRF 令牌。

---

## 4. 命令行资产（38 条 CLI 子命令）

`quant_system/__main__.py` 共注册 **38** 条顶层子命令（均可通过 `pquant <cmd>` 或 `prismquant <cmd>` 调用）：

### 4.1 启动、本地服务与交互终端（6 条）

| 子命令 | 核心职责 |
| --- | --- |
| `up` | 一键守护本机看板（`8770`）与模拟盘引擎（`--all-markets` 并行拉起美股 + 7x24 加密，`--crypto` 仅加密） |
| `dashboard` | 单独启动本机网页监控看板（默认 `127.0.0.1:8770`，支持 `--host`、`--port`、`--open`） |
| `service` | 跨终端进程管理（`status` / `stop` / `logs`，支持 `--name`、`--tail`、`--force`、`--json`） |
| `console` | 启动开发者交互式定量 REPL / 实时 TUI（支持 `--simple`、`--lang`、`-c/--exec`） |
| `status` | 查看当前系统状态摘要 |
| `autopilot` | 查看全站 16 项全自动调度中心作业清单与实时状态（`--json`） |

### 4.2 模拟盘、验收与实盘执行（8 条）

| 子命令 | 核心职责 |
| --- | --- |
| `paper` | 运行分钟级实时行情模拟盘（美股或 7x24 加密现货；支持 `--once`、`--fake-data`、`--capital`、`--strategy`、`--venue`） |
| `reset-paper` | 归档旧模拟盘账本与日志，用新虚拟本金（默认 `$10,000`）干净重启 |
| `crypto-paper` | 启动 PrismCore Alpha-X 7x24 加密永续合约独立模拟进化引擎（`--venue`、`--capital`、`--profile`、`--interval`、`--once`） |
| `paper-options` | 运行限定风险期权模拟盘检查（零融资、绝不实盘下单） |
| `validate-paper` | 校验是否满足 3 个月（90 日历天 / 60 交易日）模拟盘验收标准 |
| `soak` | 模拟盘每日 soak 证据采集与累计评估（`collect` / `status`、`--min-days`、`--json`） |
| `go-live` | 执行实盘上线门禁检查（密钥、风控上限、对账、急停演练、soak 历史；`--json`、`--out`） |
| `live` | 运行实盘交易（需通过模拟验收、`<= $100` 试水上限、PrismVault TOTP/密码解封与人工确认） |

### 4.3 研究、回测与数据准备（9 条）

| 子命令 | 核心职责 |
| --- | --- |
| `data` | 数据 onboarding 工具（`init --demo` 演示数据仓 / `sync` 真实行情同步 / `status` 覆盖查询；支持 `--market`、`--interval`、`--bars`、`--limit`、`--force`、`--json`） |
| `backtest` | 只读回测（`--mode cta` 纯数学 CTA / `h1`–`h35` 历史证伪档案查阅 / `intraday`；支持 `--market`、`--interval`、`--limit`、`--fast`、`--no-cache`） |
| `evidence` | 生成或导出 `0/35` Evidence & Falsification Ledger（`--json` / `--html` / `--svg`） |
| `h19-watchlist` | 生成 H19 四柱学术因子月度观察清单（`--source live|pre2025`、`--top`、`--json`；只读，绝不触碰 `holdout/`） |
| `evolve-report` | 生成模拟盘交易实测复盘与进化归因诊断报告（只读，`--json`） |
| `collect-options` | 只读采集嘉信实时期权链快照并计算波动率曲面与限定风险价差 |
| `scan-leaps` | 只读扫描嘉信深度实值 LEAPS 看涨替代合约（`120–365 DTE`、`0.80 Delta`、零融资） |
| `scan-8k` | 只读扫描 SEC EDGAR 最新 8-K 重大公告（可选 `--deepseek` 生成风险评估） |
| `make-bench` | 基于本地真实 CLOB L2 快照运行 PrismMake 零未来函数 Logit A-S 因果做市回测 |

### 4.4 风控、金库、连通性与算力诊断（10 条）

| 子命令 | 核心职责 |
| --- | --- |
| `kill` | 立即激活紧急停止开关（`KILL_SWITCH`），阻断全部发单 |
| `resume` | 解除紧急停止开关（金库紧急锁定时必须提供 TOTP + 主密码或 `.pqkey`） |
| `vault` | 管理零信任实盘安全金库（`--action status|seal|wipe`） |
| `risk-radar` | 只读实盘持仓风控雷达（零下单、零账号落盘、实时波动率曲面与去集中度情景） |
| `connect` | 重新发起嘉信 Schwab OAuth2 浏览器授权 |
| `smoke` | 只读查询一次 SPY 报价检查券商令牌有效性 |
| `health` | 上线前只读体检（嘉信、LLM 网关、新闻源、交易时段） |
| `net` | 实测交易所 WebSocket 端点 TCP/TLS RTT 并给出同机房选址建议（`bench --venue all|binance|bybit|okx`） |
| `channel-doctor` | 渠道连通性自检：逐域名对比直连/代理可达性，定位地域限制、HTTP 451 与代理残留 |
| `compute` | 查看本机 CPU/GPU 硬件配额并运行节流加速压测（`status` / `bench`） |

### 4.5 AI Agent、MCP 与微内核插件（3 条）

| 子命令 | 核心职责 |
| --- | --- |
| `mcp` | 启动标准 Model Context Protocol（MCP stdio JSON-RPC 2.0）工具服务器（默认 Tier-0 只读；`--allow-paper-write` 开启 Tier-1；Tier-2 实盘恒定仅限提案或急停） |
| `agent` | 一键导出全部 **11** 大本地 AI Agent 客户端（Claude Code / Cursor / OpenCode / Antigravity / OpenAI Codex / Pi Agent / DeepSeek Harness / WorkBuddy `workbuddy` / 阿里 Qoder `qoder` / Kimi Code `kimi-code` / Z Code Agents `zcode`）的 MCP 配置与通用 `SKILL.md`（`pquant agent init --client all`） |
| `plugin` | Microkernel Harness 插件管理（`list` / `enable` / `disable` / `scaffold` / `audit` / `sandbox`） |

### 4.6 供应链验签与发布前脱敏审计（2 条）

| 子命令 | 核心职责 |
| --- | --- |
| `verify-release` | 校验发布清单的 Ed25519 签名（RFC 8032）与产物 SHA-256 哈希（`--manifest`、`--signature`、`--artifacts-dir`） |
| `release-audit` | 发布前脱敏审计：扫描仓库与 wheel 是否混入专有数据、训练记录或密钥（`--wheel`、`--json`） |

---

## 5. 券商与交易所客户端成熟度分级（11 家 + Polymarket Route A）

`quant_system/venues/factory.py`（`VENUE_PRESETS`）注册了 **11** 家美股与加密交易通道，另在 `quant_system/prediction/` 独立维护链上预测市场 **Polymarket CLOB Route A** 通道。

| 序号 | 渠道名称 | 市场域 | 源码路径 | 成熟度分级 | 实盘状态与硬性安全边界 |
| :---: | --- | --- | --- | --- | --- |
| 1 | **Charles Schwab（嘉信）** | 美股现货 / ETF / 期权 | `venues/schwab_venue.py`, `broker/schwab_client.py` | **Tier 1 · 作者实机实盘验证** | 已由作者真账号实测跑通；完整 OAuth2（7 天刷新令牌寿命监测）、L1 报价、期权链、美股 5x23 扩展时段路由、模拟与门禁实盘 |
| 2 | **IBKR（盈透）** | 美股现货 / ETF | `venues/ibkr_client.py` | **Tier 2 · 实验级（仅过 Mock 与模拟）** | 已完成本地 Client Portal Gateway REST 接入与单测，**尚未经作者真人实盘资金验货** — 请务必先在模拟盘或极小额自测并欢迎提 Issue 共建验证 |
| 3 | **Alpaca** | 美股现货 | `venues/alpaca_client.py` | **Tier 3 · 客户端级（默认 Paper）** | 默认指向 Paper URL（`DEFAULT_ALPACA_PAPER_URL`），仅客户端层接入 |
| 4 | **Tradier** | 美股 / 期权 | `venues/tradier_client.py` | **Tier 3 · 客户端级（默认 Sandbox）** | 默认指向 Sandbox URL（`DEFAULT_TRADIER_SANDBOX_URL`），仅客户端层接入 |
| 5 | **Binance（币安）** | 加密现货 + 永续 | `venues/binance_client.py`, `venues/perps/binance_perp.py` | **Tier 1 · 作者实机实盘验证** | 已由作者真账号实测并通过对抗故障验证；支持可选只读私有 `userDataStream` 与定期 REST 仓位对账（默认关闭） |
| 6 | **Bybit** | 加密现货 + 永续 | `venues/bybit_client.py` | **Tier 1 · 作者实机实盘验证** | 已由作者真账号实测并通过对抗故障验证；支持 API Key/Secret 与 OAuth 凭据加载 |
| 7 | **OKX** | 加密现货 + 永续 | `venues/okx_client.py` | **Tier 2 · 实验级（仅过 Mock 与模拟）** | 已实现三元组签名、历史费率/OI 多所容灾与对抗单测，**尚未经作者真人实盘资金验货** — 请先在模拟盘/极小额验证并反馈实盘差异 |
| 8 | **Bitget** | 加密现货 + 永续 | `venues/bitget_client.py` | **Tier 3 · 底层硬禁止实盘解锁** | 支持只读/模拟；因暂不支持远端校验 API 提现权限，**默认硬禁止实盘解锁** |
| 9 | **Gate.io** | 加密现货 + 永续 | `venues/gateio_client.py` | **Tier 3 · 仅模拟 / 禁无保护实盘** | 未实现交易所端保护止损前，**禁止实盘新开仓** |
| 10 | **KuCoin（库币）** | 加密现货 + 永续 | `venues/kucoin_client.py` | **Tier 3 · 仅模拟 / 禁无保护实盘** | 未实现交易所端保护止损前，**禁止实盘新开仓** |
| 11 | **Hyperliquid** | 链上永续 DEX | `venues/hyperliquid_client.py` | **Tier 3 · 纯只读接入** | 仅开放公开行情与只读状态查询，零实盘发单路径 |
| +1 | **Polymarket CLOB（Route A）** | 链上预测市场 | `prediction/clob_live_executor.py`, `prediction/*`（15 模块） | **Tier 2 · 实验级（Route A 重构）** | 基于 659 场结算证伪快盘套利后重构；**实盘 CLOB 下单尚未经作者真金实盘验货**，请先用模拟盘或极小额测试（需可选依赖 `eth-account`） |

> 所有渠道默认均运行在**模拟盘（Paper）**；任何实盘路径都必须依次通过 `KILL_SWITCH`、PrismVault 解封、单笔名义额上限、标的精确校验、人工确认短语与实时行情溯源校验（拒绝离线/合成/代理回退报价）。详见 [`docs/GO_LIVE_RUNBOOK.md`](GO_LIVE_RUNBOOK.md) 与 [`docs/LIVE_TRADING_MANUAL.md`](LIVE_TRADING_MANUAL.md)。

---

## 6. 安全底座、插件沙箱与质量保障资产

| 安全 / 质量资产 | 源码落点 | 核心技术规格与诚实边界 |
| --- | --- | --- |
| **PrismVault 零信任安全金库** | `quant_system/security/sovereign_vault.py`, `totp_qr.py` | 密钥派生：`scrypt(N=16384, r=8, p=1)`；密文认证：`AES-256-GCM` + AAD 绑定（外层封装 Windows DPAPI / POSIX `PBKDF2-HMAC-SHA256`）；RFC 6238 TOTP 防重放集合 + 阶梯防暴破锁定（`3->15s`、`4->60s`、`5->900s`、`>=6->3600s`）；封存时立即内存清零（`seal_and_zeroize`）。属本地威胁模型，不防御同 OS 用户的 root 级失陷。 |
| **可选本地管理员认证与登录锁** | `quant_system/dashboard/auth.py`（`/api/auth/{status,setup,login,logout}`） | 本机 `localhost` 默认零摩擦免登录；可选一键开启本地管理员账密锁屏，采用加盐 `hashlib.scrypt` 派生存储、`HttpOnly; SameSite=Strict` 会话 Cookie（`pq_admin_session`，24 小时滑动 TTL）、连续 5 次失败锁定 60 秒防暴力破解，并配备顶栏一键锁屏按钮。 |
| **HMAC 防篡改审计链** | `quant_system/security/audit_chain.py` | 追加式 SHA-256 哈希链 + 逐条 HMAC 认证 + `.watermark.json` 头部水印；可检测篡改、尾部截断、文件删除、清空与 v1 降级攻击。 |
| **KILL_SWITCH 与不可变实盘红线** | `quant_system/risk/gate.py`, `dashboard/risk_overview.py` | Fail-Closed 紧急停机开关（`pquant kill` / 前端按钮 / 对账严重漂移自动触发）；底层代码硬锁实盘试水上限 `<= $100`、`1.0x` 零融资与模拟盘验收期，UI 与 AI 均不可绕过。 |
| **子进程隔离插件沙箱（M2）** | `quant_system/harness/plugin_sandbox.py`, `sandbox_worker.py` | 外部插件运行于独立子进程，采用行分隔 JSON IPC；强制以 `plugin.json` 权限声明为上界（`KNOWN_PLUGIN_PERMISSIONS` 白名单），子进程内挂载 `sys.addaudithook` 拦截未授权的 `fs:write` / `network` / `process` / `ctypes`，单次调用超时直接强杀 worker。`.prismquant/plugins/` 下用户插件默认绝不自动执行（需 `PRISMQUANT_TRUST_USER_PLUGINS=1`）。诚实边界：属合作式 Python 审计钩子，非 OS 容器沙箱；Windows 缺少 `RLIMIT_AS`。详见 [`docs/SANDBOX.md`](SANDBOX.md) 与 [`docs/PLUGIN_SECURITY.md`](PLUGIN_SECURITY.md)。 |
| **Ed25519 发布签名清单** | `quant_system/security/release_manifest.py`, `release_keys.json` | 纯 Python 实现 RFC 8032 Ed25519 验签 + 规范化 JSON + 产物 SHA-256 校验（`pquant verify-release`）；内置受信任公钥锚，无锚时默认 Fail-Closed 拒绝；私钥离线保存。详见 [`docs/RELEASE_SIGNING.md`](RELEASE_SIGNING.md)。 |
| **自动化测试与 CI 质量门禁** | `tests/`（`118` 个测试文件）、`scripts/` | 离线隔离 Pytest 回归测试套件；配合 `ruff`、`check_module_contracts.py`（`197` 模块、`647` 条边、`0` 违规）、`frontend_audit.py`（`9` 个 JS、`880` 键、`0` 缺失）、`pquant release-audit` 与 `examples/quickstart_demo.py`。 |
