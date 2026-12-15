# PrismQuant `v0.31.5` · Lumen OS 1.5 新人从零使用教程 (Beginner's Guide)

> **欢迎使用 PrismQuant `v0.31.5`（PyPI 包名 `prismquant-os`，基于 Lumen OS 1.5）**：这是一套完全运行在你本机电脑上的开源多市场量化研究与交易操作系统，原生支持 **传统美股（Charles Schwab / IBKR）**、**7×24 加密永续合约（Binance / Bybit / OKX）** 以及 **Polymarket 预测市场**。  
> 全系统默认运行在 **模拟盘（Paper Mode）**，不触碰真实资金；Web 看板（默认 Android 16 Material You M3 Expressive / 可一键切换 Classic Aurora Glass）与 CLI 均原生支持 **8 种语言零刷新实时切换**（简中 / 繁中 / English / 日本語 / 한국어 / Deutsch / Français / Español），无需付费大模型 API 即可零成本跑通全部核心数学引擎。

---

## 第一步：安装环境与注册全局 `pquant` / `prismquant` 命令

### 1. 环境要求
- **Python 3.11 或 3.12**（Windows 安装时建议勾选 `Add python.exe to PATH`）
- **Git**（用于克隆或同步源码，可选）

### 2. 安装方式：PyPI 一行安装 或 源码虚拟环境安装（Windows PowerShell 示例）

方式 A（PyPI 快速体验）：
```powershell
pip install prismquant-os
pquant --version   # 预期输出: pquant 0.31.5
```

方式 B（源码开发安装，进入项目根目录，例如 `C:\Projects\PrismQuant`）：

```powershell
cd <你的项目路径>\PrismQuant
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e .
# 可选：安装 Numba CPU 加速包（显著加速 HMM / CTA 回测）
# pip install -e ".[accel-cpu]"
```

> 安装完成后即可在终端直接使用简短命令 **`pquant`**（等价于 `prismquant`）。若在新窗口提示找不到命令，请将 `<项目路径>\.venv\Scripts` 加入系统 `Path` 环境变量并重开终端；也可随时打开看板「设置 → 命令与实盘手册」直接复制带绝对路径的免激活命令。

---

## 第二步：30 秒启动双市场引擎并认识全新界面

### 1. 一键拉起看板 + 美股 & 加密双市场模拟盘（推荐）
```powershell
pquant up --all-markets --port 8770
```
该命令通过 M1 监督器同时拉起并守护：
1. 本机 Web 控制台 `http://127.0.0.1:8770/`（仅监听本机回环地址，外网无法访问）；
2. 美股模拟盘（默认 `pure_math_cta`）+ 7×24 加密永续模拟盘（默认 **Pure-Math CTA × Alpha-X v3**）+ 预测市场巡检。

> 实用分支命令：只想跑加密模拟盘用 `pquant up --crypto`；只想开看板用 `pquant dashboard --open`；查看托管服务状态用 `pquant service status`，优雅停机用 `pquant service stop`。

### 2. 多标签页独立盯盘（美股与币安互不串台）
浏览器支持同时打开两个标签页，各渠道状态彻底隔离：
- **美股工作区**：`http://127.0.0.1:8770/?venue=schwab`
- **币安工作区**：`http://127.0.0.1:8770/?venue=binance`

### 3. 认识顶部悬浮导航岛（Lumen OS 1.5）
- **左侧品牌与心跳**：`PrismQuant · Lumen OS` 实时同步状态灯与时钟。
- **中间核心分区与独立一级风控中心**：
  1. **行情与交易**：实时账户净值、TradingView Lightweight Charts 液态玻璃 K 线主舞台、持仓/成交与引擎控制；
  2. **风控中心（3×2 全对称六层防御）**：跨全市场/美股/加密永续统一渲染 L1–L6 六层纵深风控（加密永续全局杠杆硬上限 `<= 30x`，固定杠杆 `>= 5x` 触发高风险确认弹窗）、敞口矩阵与实时拦截审计流；
  3. **研究台（Lumen OS 1.5）**：6 步专业量化实验室（Overview / Features / Factor Lab / Fast Backtest / Regime HMM / CTA）、自定义 22px 液态玻璃日期选择器与阻尼弹簧 LLM 调度抽屉；
  4. **独立交易**：专业三栏手动下单终端（K 线 `GET /api/terminal/klines` + 订单票据 + L2/L1 盘口与逐笔，支持会话级 1-Click 实盘快单）；
  5. **预测市场**：Polymarket 实时盘口、净优势评估与模拟复盘。
- **右侧快捷工具区**：
  - **金库状态胶囊**：显示本地 `PrismVault` 是否未初始化、已封存或已解封；
  - **日间 / 夜间主题切换 & 可选管理员锁屏**：清透珠光白 ↔ 深邃极光暗夜双主题；启用本地管理员登录锁后，`/evidence` 证伪账本页亦同步受鉴权保护（未认证返回 `401`）；
  - **KILL / 恢复**：红色 `KILL` 为毫秒级全局急停熔断按钮；
  - **系统设置（齿轮图标）**：集中管理 8 语种切换、M3 Expressive / Aurora Glass 双风格切换、5 大核心策略 + 自定义 `.py` 6 门禁 AST 沙箱插件（9 个学术/未验证基线收于折叠抽屉，`prismflow_ast_rmt` 已退役）、渠道授权、AI 网关、风控、安全金库、手册与 **「关于系统」** 光学信息页；
  - **最右侧小铃铛**：真毛玻璃实时通知中心，按「全部 / 交易 / 风控 / 系统」分类回看，并支持一键静音勿扰。

---

## 第三步：三大市场 + 独立交易台 + Lumen OS 1.5 快速上手

### A. 传统美股分区（Charles Schwab / IBKR）
1. **选择渠道**：打开「系统设置 → 交易渠道与向导」选择 **Charles Schwab** 或 **IBKR**；
2. **嘉信 OAuth2 授权（每 7 天续期）**：填入 App Key / Secret → 点击生成登录页完成官方授权 → 将浏览器跳转的 `https://127.0.0.1/?code=...` 完整链接粘贴回填（或终端执行 `pquant connect` + `pquant smoke`）；
3. **默认纯数学 CTA 与 5 大核心策略**：美股默认运行 `pure_math_cta`（纯数学 Ledoit-Wolf + QP + 波动率目标，无需本地大模型也能稳定运转；避险防御腿 `SHY` 自动豁免单股 2% 上限），也可在「设置 → 策略库与标的池」切换其余 4 个核心内置策略（`broad_quant_50`、`intraday_pulse`、`core_index`、`alpha_stock_swing`），或通过 **自定义 `.py` 6 门禁 AST 沙箱工作台**（毛玻璃 `0%->100%` 审计弹窗 + 只读源码检查器）导入自己的策略插件。

### B. 7×24 加密永续分区（Binance / Bybit / OKX）
1. **零密钥直跑模拟盘**：无需任何 API Key 即可通过免 451 `binance.vision` + Bybit V5 / OKX V5 真实资金费率/OI 容灾源 7×24 运行模拟盘；
2. **Pure-Math CTA × Alpha-X v3**：默认启用 `low_friction_mtf_1h_v3_derivs`（`1h/4h/1d` 多周期趋势合成、12 小时低频调仓节流、`Maker 0.02%` 优先降费、逐仓 `ISOLATED` 与 `+1.80R` 保本后赢家安全加仓）；
3. **稳定交互 K 线**：内置跨币种实时 tick 防串台校验与固定不折行工具栏，支持一键切换周期、EMA/BOLL/VWAP、HMM 体制色带与止损/强平线。

### C. 独立下单终端（Trading Terminal）
- 顶部点击 **「独立交易」** 进入，支持全市场实时搜索任意美股或加密合约（自动按当前渠道过滤标的）；
- 左栏查看交互 K 线与副图，中栏下达限价/市价模拟单并查看订单/持仓/成交，右栏实时跳动 L2 盘口与逐笔成交；
- 默认锁定在 **模拟盘（Paper）**，切换 **实盘（Live）** 需通过 `KILL` + `PrismVault` + 单笔资金硬帽 + 手输标的四重门禁。

### D. Lumen OS 1.5 五大研究实验室
- 首次使用可运行 `pquant data init --demo --market all`（离线体验）或 `pquant data sync --market crypto --interval 1h --limit 2000`（拉取真实行情与资金费率/OI）；
- 在「研究台」内可依次完成：6 因子截面赛马（`Overview`）→ 真实逐笔 Footprint 与防泄漏特征筛查（`Features`）→ 无 `eval` 安全 AST 因子公式验台（`Factor Lab`）→ 严格因果 4-State HMM 体制识别（`Regime`）→ 80/20 硬锁盲测与 Walk-Forward 验算（`Strategy`）。

### E. Polymarket 预测市场分区
- 默认自带虚拟模拟本金，展示盘口定价与本地量化模型概率差、扣费净优势（Net Edge）、Brier Score 复盘与自治巡检日志，绝不消耗真实 USDC。

---

## 第四步：8 语种切换与可选 AI 网关配置

1. **8 语种零刷新切换**：
   - **Web 看板**：「系统设置 → 通用与外观 → 界面语言」，可在 **简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español** 之间瞬时切换；
   - **CLI 终端**：运行 `pquant console --lang ja`（支持 `zh-CN/zh-TW/en/ja/ko/de/fr/es`），或在 REPL 内直接输入 `lang en` / `lang zh-CN` 实时切换。
2. **可选 AI 大模型网关（$0 起步）**：
   - 核心 CTA 决策与风控全为本地纯数学，不配 AI 也能 100% 跑通；
   - 如需启用只读 AI 科研审稿官与事件解读，可在「系统设置 → AI 模型网关」选择免费本地 **Ollama** 或 **DeepSeek / OpenAI / Gemini / OpenRouter**；也可用 `pquant agent init --client all` 一键接入全部 **13 大本地 AI Agent 客户端**（Antigravity / Claude Code / Cursor / Codex / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / Qoder / Kimi Code）。

---

## 第五步：安全金库（PrismVault）与从模拟到实盘（4 步清单）

模拟盘阶段无需配置金库。准备接入实盘前，请按顺序执行：
1. **初始化 PrismVault**：在「系统设置 → 安全金库与 MFA」设置交易主密码、绑定手机 Authenticator（TOTP）并离线备份 `.pqkey`（支持按需开启定时自动封存或本机永久解封）；
2. **跑满模拟浸泡与上线门禁**：执行 `pquant soak status` 与 `pquant go-live check` 确认无阻断项；
3. **配置最小权限 API 并阅读手册**：仅开「读取 + 交易」，严禁开启提币权限并绑定 IP 白名单；在实盘解锁弹窗中完整阅读并勾选《实盘交易手册》；
4. **随时掌握急停**：任何异常点击顶栏红色 **`KILL`** 或执行 `pquant kill`，毫秒级冻结新开仓并切回模拟盘。

---

## 第六步：新人高频问题速查（FAQ）

- **Q1：输入 `pquant up` 提示找不到命令怎么办？**  
  在项目根目录运行 `.\.venv\Scripts\python.exe -m pip install --no-deps -e .`，并将 `.venv\Scripts` 加入系统环境变量 `Path` 后重开终端；也可直接使用 `.\.venv\Scripts\python.exe -m prismquant up --all-markets`。
- **Q2：如何设置 Windows 开机自动后台启动看板和双市场模拟盘？**  
  在项目根目录下用 PowerShell 注册 `PrismQuant-AutoStart` 计划任务指向 `scripts\autostart_up.ps1`（完整复制命令见 `docs/commands/COMMANDS_ZH_CN.txt` 第 1.3 节）。
- **Q3：为什么策略长时间观望不开仓？**  
  纯数学 CTA v3 启用了 12 小时低频调仓节流、锯齿震荡市过滤、资金费率拥挤防线与开盘防插针保护，目的是过滤无优势噪音并节省手续费磨损；可在通知中心或策略卡片查看具体状态原因。
- **Q4：嘉信理财行情报错或认证失效？**  
  嘉信 OAuth Refresh Token 每 7 天强制过期，在「系统设置 → 交易渠道与向导」重新授权或终端运行 `pquant connect` 即可 30 秒续签。
- **Q5：如何把模拟盘资金干净重置回 `$10,000`？**  
  执行 `pquant reset-paper`（自动归档旧账本后干净重启）；预测市场模拟盘可直接在界面右上角点击「重置」。
- **Q6：在哪里查看版本、仓库与法律声明？**  
  打开「系统设置」左侧栏最底部 **「关于系统」** 即可查看 PrismQuant × Lumen OS 1.5 架构信息、官方 GitHub 仓库与完整版权/风险声明。
