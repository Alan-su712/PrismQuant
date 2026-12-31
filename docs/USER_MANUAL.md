# PrismQuant `v0.41.0` 命令行与操作使用手册 (User & CLI Manual)

> 本项目（PyPI 包名 **`prismquant-os`**，当前 `v0.41.0` · `Lumen OS 2.0`）已全面采用标准跨平台命令行接口（共 **42** 个顶层 CLI 命令，入口别名 `pquant` / `prismquant`，内置 `pquant console` 交互操作台）与本地网页控制台（Android 16 Material You M3 Expressive / 经典极光玻璃双风格），不再依赖 `.bat` 批处理脚本；支持 **5 大核心内置策略 + 自定义 `.py` 6 门禁 AST 沙箱插件工作台**（`strategy import <file.py>`）。  
> 安装方式：`pip install prismquant-os`（或源码开发安装 `pip install -e ".[dev]"`）。所有命令均可在项目根目录下的 **PowerShell / CMD / Bash / Zsh** 直接执行。  
> 若已激活虚拟环境（`.venv`），可直接输入 `pquant <命令>` 或 `prismquant <命令>`；未激活虚拟环境时，在 Windows 下使用 `.\.venv\Scripts\python.exe -m prismquant <命令>`（macOS/Linux 使用 `.venv/bin/python -m prismquant <命令>`）。

---

## 一、日常核心启动命令

| 功能场景 | 标准 CLI 命令（已激活 `.venv`） | Windows 免激活直跑命令 |
| :--- | :--- | :--- |
| **一键同时启动看板 + 模拟盘** | `prismquant up` | `.\.venv\Scripts\python.exe -m prismquant up` |
| **一键启动看板 + 加密合约模拟盘** | `prismquant up --crypto` | `.\.venv\Scripts\python.exe -m prismquant up --crypto` |
| **仅启动网页看板并自动打开浏览器** | `prismquant dashboard --open` | `.\.venv\Scripts\python.exe -m prismquant dashboard --open` |
| **仅启动美股/当前渠道模拟盘引擎** | `prismquant paper` | `.\.venv\Scripts\python.exe -m prismquant paper` |
| **仅启动 7×24 加密合约 Alpha-X 模拟盘** | `prismquant crypto-paper --interval 30` | `.\.venv\Scripts\python.exe -m prismquant crypto-paper --interval 30` |
| **打开交互式开发者 CLI 操作台** | `prismquant console` | `.\.venv\Scripts\python.exe -m prismquant console` |

> **提示**：看板默认监听 `http://127.0.0.1:8770/`（仅本机回环访问，保障密钥与资金安全）。启动后，Polymarket 预测市场 7×24 自治巡检（每秒 1 次）与全站零费用自动化雷达会随看板自动常驻运行。

---

## 二、嘉信理财（Charles Schwab）OAuth 授权与运维

嘉信 OAuth Refresh Token 每 **7 天**需重新浏览器登录续期一次，提供 **3 种等价方式**：

1. **网页看板直接授权（推荐）**：打开 `http://127.0.0.1:8770/` → 右上角「操作台设置」→「交易渠道」→ 选中 **Charles Schwab** → 点击「生成并打开嘉信登录页」，登录后复制跳转回 `https://127.0.0.1/?code=...` 的完整网址粘贴提交即可。
2. **CLI 操作台内授权**：进入 `prismquant console`，输入 `schwab auth`（或 `connect`）。
3. **终端一行命令授权**：
   ```powershell
   prismquant connect
   # 或
   .\.venv\Scripts\python.exe -m prismquant connect
   ```

只读检验令牌是否生效（不下单、不花 AI 费用）：
```powershell
prismquant smoke
prismquant health
```

---

## 三、诊断、风控雷达、期权与选股工具（全部 $0 零下单）

| 功能 | 标准 CLI 命令 | 说明 |
| :--- | :--- | :--- |
| **系统上线前全项只读体检** | `prismquant health` | 检查嘉信/交易所连通、AI 网关、新闻流与美股交易时段 |
| **查看系统当前状态摘要** | `prismquant status` | 输出当前模式、策略、现金净值与持仓概览 |
| **实盘持仓风控雷达** | `prismquant risk-radar` | 100% 只读扫描真实持仓集中度、波动率曲面与 8-K 公告 |
| **采集 OPRA 期权链快照** | `prismquant collect-options` | 只读抓取 SPY/QQQ/IWM 及核心科技股实时期权链至 `.runtime/` |
| **扫描深度实值 LEAPS 合约** | `prismquant scan-leaps` | 只读扫描 120–365 DTE 零融资期权替代机会 |
| **生成 H19 月度四柱选股清单** | `prismquant h19-watchlist --top 20` | 只读学术因子选股观察清单 |
| **模型复盘与进化诊断报告** | `prismquant evolve-report` | 输出模拟盘实测绩效、MFE/MAE 归因与基因进化摘要 |
| **检验模拟盘 90 天验收进度** | `prismquant validate-paper` | 检查是否达到 90 日历天 / 60 交易日模拟盘标准 |
| **离线只读历史回测** | `prismquant backtest --mode h35` | 纯离线点时回测，绝不碰实盘账户与 `holdout/` |
| **EDFS 事件驱动漏斗证伪调度器** | `prismquant scheduler status` | 查看/步进/重置 EDFS 证伪漏斗调度器（支持 `status` / `tick` / `reset`，追加记录至 `edfs_trials.csv`） |
| **查看合约模拟盘** | `prismquant perp status` | 只读本地模拟账本。查看净值、上次计算、空仓原因、已核笔数和最近一笔平仓。加 `--json` 可读取结构化结果。 |
| **加密衍生品工具** | `prismquant perp scan` | 支持 `scan` / `drift` / `carry` / `pit` / `audit`。`perp alpha-x` 会运行一轮策略。 |
| **预测市场三支柱工具集** | `prismquant predict scan` | 支持 `scan` / `arb` / `deribit` / `gates` / `ledger` 预测市场净优势与账本查询 |
| **生存纪律与容错边际评分** | `prismquant survival status` | 管理 0–100 生存容错评分与前向静默观察期门禁 |
| **本地数据仓初始化与同步** | `prismquant data init --demo --market all` | 初始化零密钥演示仓或执行 `data sync` / `data status` 管理本地 DuckDB 富数据仓 |
| **生成 / 导出 0/35 证伪账本** | `prismquant evidence --json` | 导出 0/35 科学证伪账本（JSON / 交互 HTML / 矢量 SVG 卡片） |
| **纸交易浸泡证据与上线门禁** | `prismquant soak status` / `go-live check` | 收集/评估每日模拟浸泡证据并执行实盘上线阻断项核验 |
| **金库状态与插件权限审计** | `prismquant vault status` / `plugin audit` | 检查零信任金库状态（支持立即封存）或审查微内核插件清单与子进程沙箱权限 |
| **托管守护服务与连通自检** | `prismquant service status` / `channel-doctor` | 查看/停止 `pquant up` 托管服务，并逐域名比对直连与代理可达性 |

### 每日定时采集期权链（替代原定时脚本）

- **Windows（PowerShell 管理员运行，美股周一至周五盘中自动采集）**：
  ```powershell
  $workDir = (Get-Location).Path
  $cmd = "cmd /c cd /d `"$workDir`" && `".venv\Scripts\python.exe`" -m prismquant collect-options"
  schtasks /Create /TN "PrismQuant_CollectOptions" /TR $cmd /SC WEEKLY /D TUE,WED,THU,FRI,SAT /ST 03:45 /F
  # 查看状态：schtasks /Query /TN "PrismQuant_CollectOptions" /V /FO LIST
  # 删除任务：schtasks /Delete /TN "PrismQuant_CollectOptions" /F
  ```
- **macOS / Linux（`crontab -e`）**：
  ```cron
  45 3 * * 2-6 cd /path/to/PrismQuant && .venv/bin/python -m prismquant collect-options >> .runtime/quant_system/logs/options_cron.log 2>&1
  ```

---

## 四、账本重置、紧急停止与强认证恢复

| 操作 | 标准 CLI 命令 | 安全说明 |
| :--- | :--- | :--- |
| **重置美股模拟盘为 `$10,000`** | `prismquant reset-paper` | 自动归档备份旧模拟账本后再重置，需先停止正在运行的模拟盘进程 |
| **紧急停止并封存金库 (`KILL`)** | `prismquant kill` | 毫秒级写入 `KILL_SWITCH`、强制切回模拟盘并清零内存解密密钥 |
| **双因子强认证解除急停** | `prismquant resume` | 已启用 PrismVault 时必须通过 Authenticator 6 位动态码 + 主密码 / 安全问题 / `.pqkey` |
| **启动受控实盘主循环** | `prismquant live` | 须先完整阅读 [`docs/LIVE_TRADING_MANUAL.md`](LIVE_TRADING_MANUAL.md) 并完成金库与 MFA 认证 |

---

## 五、交互式 CLI 操作台（`prismquant console`）常用内置指令

进入 `prismquant console` 后可直接键入以下命令（支持 Tab 自动补全与 **8 语种实时切换**：`zh-CN / zh-TW / en / ja / ko / de / fr / es`）：

- `commands` / `manual`：在终端内直接查看完整命令速查手册
- `live-manual`：在终端内查阅《PrismQuant 实盘交易手册》核心铁律与风险清单
- `schwab auth`（或 `connect`）：在操作台内交互式重新授权嘉信 OAuth2
- `status` / `doctor` / `watch`：查看实时状态、执行 `$0` 体检或打开全屏 Live TUI 仪表盘
- `partition [us_equity|crypto_omni|prediction]`：在美股、加密永续、预测市场三大域之间切换
- 在操作台输入 `perp status` 只查看合约模拟盘。普通 `status` 也会单列合约数据。四小时策略只统计资金费完整的平仓。计算超过五分钟没更新时显示滞后。`perp paper` 会运行一轮模拟。
- `perp scan|paper|audit` & `predict scan|bet`：直接操作加密永续引擎与预测市场
- `strategy template|import|list`：导出标准 `.py` 策略模板、执行 6 门禁 AST 沙箱导入安检并查看策略目录
- `live arm` / `live disarm`：开启（须先确认已读实盘交易手册 + MFA）或关闭实盘模式
- `kill` / `resume`：应急急停与强认证恢复

---

## 六、本地 Web 控制台核心交互指南（`http://127.0.0.1:8770/`）

1. **首次启动 5 步交互式引导向导（Onboarding Wizard）**：
   - 全新工作区打开看板时自动唤起，依次完成：**启动模式选择**（**0 API 极速体验模式 Zero-API Sandbox** vs **券商与实盘 API 接入模式 Broker & Live API**）→ **可选本地管理员账户设置** → **券商与 AI 网关配置** → **创建首个 CTA 策略** → **阅读新手量化知识科普手册**。
   - 内置科普手册原文位于 [`docs/QUANT_BEGINNER_GUIDE.md`](QUANT_BEGINNER_GUIDE.md)，随时可在 **设置 → 手册与指南 → 新手量化知识科普手册** 中重温截面/时序分析、盘口/Footprint/OFI、因子 `RankIC`/`ICIR`/`t` 值/半衰期、CTA 与六层风控。
2. **双 UI 设计风格零刷新切换（Dual UI Style Switcher）**：
   - 在 **设置 → 常规与外观** 中可一键零刷新切换 **Android 16 Material You（M3 Expressive）**（默认）与 **Classic Aurora Glass（经典极光毛玻璃）**，选择自动通过 `localStorage` 跨标签页持久化。
3. **可选本地管理员账户与登录锁屏（Optional Local Admin Auth）**：
   - 本机 `localhost` 默认**免登录零摩擦直进**；如需防止他人操作本机终端，可在引导向导或设置中一键开启管理员账户锁屏（`/api/auth/{status,setup,login,logout}`，加盐 `hashlib.scrypt` + `HttpOnly; SameSite=Strict` 会话 Cookie + 连续 5 次错误锁定 60 秒），并支持点击顶栏锁屏按钮随时锁定会话。开启管理员认证后，`/evidence` 证伪账本页面亦同步受鉴权保护（未认证访问返回 `401`）。
4. **独立交易终端增强（Independent Trading Terminal）**：
   - **TradingView 液态玻璃 K 线主舞台**：行情图表采用 TradingView Lightweight Charts 液态玻璃主舞台（`GET /api/terminal/klines`），支持多周期无缝切换与高频盘口叠加。
   - **会话级一键极速实盘下单（1-Click Fast Live Order）**：实盘通道提供可选开关（须通过行内二次确认方可开启，仅限当前浏览器会话有效）；开启后跳过重复的二步确认弹窗，但**全部 4 道后端硬风控门禁与单笔金额上限仍然严格强制执行**，且每笔极速实盘委托在审计日志中显式标注 `fast_order: true`。
   - **Schwab 23H 盘前/盘后/夜盘实时报价**：`TradingTerminalService` 在美股扩展时段优先合并 Schwab `extended` 实时盘口，保障夜盘 NBBO、时间戳与尾根 1m K 线持续实时刷新。
5. **6 层风控指挥中心（3×2 全对称布局 & 杠杆硬天花板）**：
   - 全部 3 个范围（**全市场 All Markets**、**美股现货 US Equities**、**加密合约 Crypto Perps**）均渲染完整的 **3×2 六层网格**（美股域含 **US 23H Extended-Hours Guard**，加密域含 **Crypto Vol, Carry & Regime Gate**），下方衔接全宽无空白缝隙的持仓敞口矩阵与实时拦截审计流。
   - **加密永续全局杠杆硬上限 `<= 30x`**：全局杠杆严格封顶 `30x`（原 `40x` 档位已永久移除），固定杠杆设定 `>= 5x` 时强制弹出高杠杆风险确认弹窗。
6. **5 大核心策略 + 自定义 `.py` 6 门禁 AST 沙箱工作台与研究台增强**：
   - 策略目录聚焦 **5 大核心内置策略**（`pure_math_cta`、`broad_quant_50`、`intraday_pulse`、`core_index`、`alpha_stock_swing`），9 个学术/未验证基线收纳于可折叠抽屉（`prismflow_ast_rmt` 已正式退役）。内置 **保守防御 / 均衡全天候 / 积极动量** 三套 CTA 预设及可视化参数控件：`cta_profile`、`cta_lookback_days`、`cta_target_vol_pct`、`cta_rebalance_bars`、`cta_turnover_buffer`、`cta_corr_cluster_damping`。
   - **自定义 `.py` 6 门禁 AST 沙箱插件**：支持上传/粘贴/目录热加载 `.py` 策略，配备毛玻璃 `0% -> 100%` 实时审计弹窗与只读源码检查器，通过后以 `paper_only` 准入并受 6 层硬风控保护。
   - 研究台配备 **2×6 12-KPI 遥测带**、**自定义 22px 液态玻璃日期选择器**、**阻尼弹簧 LLM 调度抽屉** 与加速版两阶段快速回测（Stage A vs Stage B）。

---

## 七、本地 AI Agent 与 13 客户端 STDIO MCP 集成

PrismQuant 内置标准 STDIO MCP Server，支持一键为全部 **13 大本地 AI 客户端**（`antigravity`、`claude-code`、`cursor`、`codex`、`opencode`、`openclaw`、`hermes`、`pi`、`deepseek-harness`、`zcode`、`workbuddy`、`qoder`、`kimi-code`）导出 MCP 配置文件与通用 `SKILL.md`（详见 [`docs/AGENT_INTEGRATION_ZH.md`](AGENT_INTEGRATION_ZH.md)）：

| 功能 | 标准 CLI 命令 | 说明 |
| :--- | :--- | :--- |
| **启动只读 STDIO MCP Server（默认）** | `prismquant mcp` | 默认 Tier-0 严格只读，零实盘发单权限 |
| **启动含模拟盘调参的 MCP Server** | `prismquant mcp --allow-paper-write` | 解锁 Tier-1 非实盘参数热调与插件启停（实盘仍仅限提案或急停） |
| **一键导出全部 13 客户端配置 + `SKILL.md`** | `prismquant agent init --client all` | 输出至 `.prismquant/agents/`（含 Antigravity / Claude Code / Cursor / Codex / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / Qoder / Kimi Code 全部 13 家） |
| **导出单个指定客户端配置** | `prismquant agent init --client workbuddy` | `--client` 可选全部 13 端：`antigravity`、`claude-code`、`cursor`、`codex`、`opencode`、`openclaw`、`hermes`、`pi`、`deepseek-harness`、`zcode`、`workbuddy`、`qoder`、`kimi-code` |

---

> **重要提醒**：在开启任何渠道（美股 / 加密永续 / Polymarket 预测市场）的真实资金自动交易前，**必须完整阅读 [`docs/LIVE_TRADING_MANUAL.md`](LIVE_TRADING_MANUAL.md)**。
