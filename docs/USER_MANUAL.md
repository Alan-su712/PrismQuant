# PrismQuant 命令行与操作使用手册 (User & CLI Manual)

> 本项目已全面采用标准跨平台命令行接口（CLI）与本地网页控制台，不再依赖 `.bat` 批处理脚本。  
> 所有命令均可在项目根目录下的 **PowerShell / CMD / Bash / Zsh** 直接执行。  
> 若已激活虚拟环境（`.venv`），可直接输入 `prismquant <命令>` 或 `pquant <命令>`；未激活虚拟环境时，在 Windows 下使用 `.\.venv\Scripts\python.exe -m prismquant <命令>`（macOS/Linux 使用 `.venv/bin/python -m prismquant <命令>`）。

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

进入 `prismquant console` 后可直接键入以下命令（支持 Tab 自动补全与 `en / zh-CN / zh-TW` 三语切换）：

- `commands` / `manual`：在终端内直接查看完整命令速查手册
- `live-manual`：在终端内查阅《PrismQuant 实盘交易手册》核心铁律与风险清单
- `schwab auth`（或 `connect`）：在操作台内交互式重新授权嘉信 OAuth2
- `status` / `doctor` / `watch`：查看实时状态、执行 `$0` 体检或打开全屏 Live TUI 仪表盘
- `partition [us_equity|crypto_omni|prediction]`：在美股、加密永续、预测市场三大域之间切换
- `perp scan|paper|audit` & `predict scan|bet`：直接操作加密永续引擎与预测市场
- `live arm` / `live disarm`：开启（须先确认已读实盘交易手册 + MFA）或关闭实盘模式
- `kill` / `resume`：应急急停与强认证恢复

---

> **重要提醒**：在开启任何渠道（美股 / 加密永续 / Polymarket 预测市场）的真实资金自动交易前，**必须完整阅读 [`docs/LIVE_TRADING_MANUAL.md`](LIVE_TRADING_MANUAL.md)**。
