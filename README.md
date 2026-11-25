# PrismQuant（棱镜量化）V0.9.0 Preview

> **Spectral Manifold & Counterfactual Self-Evolving Quant Terminal**  
> 面向专业量化开发者的本机多渠道量化终端（内置新手引导模式）：**专业开发者 REPL 控制台 + 5 标签 Web 调参抽屉 + 8 大第三方 AI 网关 + 5 大证券与加密现货渠道 + V4.5 十维实验数学自进化内核**。所有代码与数据均运行在你的本地电脑，所有 API 凭据均采用 **Windows DPAPI 本机加密**（永不回显明文）。

---

## 核心特性概览

1. **双端可视化操作台（告别纯只读看板）**
   - **网页端侧滑设置抽屉**：打开看板 `http://127.0.0.1:8770/` 点击右上角 **`⚙ 操作台设置`**，即可直接配置模型网关、切换证券/加密渠道、录入 DPAPI 加密密钥并执行 `$0` 连通性实测。
   - **独立命令行交互操作台**：双击 **`打开CLI操作台.bat`** 或运行 `python -m prismquant console`（安装后可直接运行 `pquant console`）。
2. **8 大主流第三方 AI 模型网关自由切换**
   - 内置 **DeepSeek 官方、OpenAI、OpenRouter、Google Gemini、阿里通义千问（百炼）、硅基流动（SiliconFlow）、Ollama 本地离线 `$0` 模型** 及任意 **自定义 OpenAI 兼容接口**。
   - AI 仅负责新闻与 SEC 8-K 重大公告红黄绿灯过滤（红灯禁开新仓、黄灯减半、**永不拦截止损卖出**），并带原子预算锁保护。
3. **5 大证券与 7×24 加密现货渠道（双轨物理隔离）**
   - **美股常规证券轨道（NYSE / NASDAQ）**：**Charles Schwab（嘉信理财）**、**Interactive Brokers（IBKR 盈透证券 Client Portal Gateway）**。
   - **7×24 加密现货轨道（Cash / Spot Only）**：**Binance（币安现货）**、**Bybit V5 现货**、**OKX V5 现货币币**。模拟盘支持 **`$0` 免密钥公开行情直连**；硬件级锁定纯现货（`tdMode="cash"`、`isLeverage=0`，严禁永续合约与杠杆借贷），账本独立存放于 `.runtime/crypto_<venue>/`。
4. **十维实验数学流形 & 三核自研自进化内核（`V4.5`）**
   - 粗糙路径三阶签名 & 厄米特 Lévy 领滞网络、Sliced-Wasserstein-2 测地流形、自激 Hawkes 传染临界度、TDA 持续同调 $H_0/H_1$、Koopman 谱分解、Student-$t$ 卡尔曼滤波与 Ledoit-Wolf WDRO 镜面下降；
   - `SE-SymEvo` 影子育苗基因舱（样本外 $t \ge 1.6$ 方可晋升）、`FACI-AdaHedge` 保形在线博弈、`CSEvo` 反事实三宇宙平行影子账本赛马。

---

## 每天怎么用（双击即可）

0. **`打开CLI操作台.bat`**：首次使用或在终端下切换 AI 模型厂商、切换美股/加密渠道、加密录入 API Key、一键测速。
1. **`一键启动模拟盘+看板.bat`**（推荐）：同时拉起模拟盘引擎与本机监控看板（`http://127.0.0.1:8770/`），在网页右上角 **`⚙ 操作台设置`** 中可随时管理所有配置。
2. **`系统体检.bat`**：开盘前只读检查当前激活渠道、AI 网关、新闻流与交易时段，零下单、零 Token 消耗。
3. **`重新授权嘉信.bat`**：使用嘉信渠道时约每 7 天授权一次。
4. **`持仓风控雷达.bat`** / **`生成H19选股清单.bat`** / **`采集期权链.bat`**：100% 只读实盘风控诊断、H19 四柱月度选股观察与期权波动率曲面沉淀。
5. **`紧急停止.bat`**：任何异常随时触发 `KILL_SWITCH`，立即禁止一切新开仓。

---

## 3 个月模拟盘 → 验收 → 实盘硬门禁

- 模拟盘默认虚拟本金 `\$10,000`；必须连续通过 **3 个月（90 个日历日 / 60 个美股交易日）** 零崩溃运行，且逐笔成交、手续费与融资利息同账本严格吻合（误差 `< \$0.01`）。
- 运行 `.venv\Scripts\python.exe -m prismquant validate-paper` 核验验收结论。
- 达标后启动 `live` 仍须满足 **实盘试水资金上限 `≤ \$100`**、实盘永久零融资（`1.0×` 整股），并在交互式终端亲手输入确认句方可解锁。

---

## 命令行速查（`prismquant` 与 `quant_system` 均完全兼容）

```powershell
.venv\Scripts\python.exe -m prismquant console                                        # 启动交互式 CLI 操作台
.venv\Scripts\python.exe -m prismquant dashboard --open                               # 启动本机网页看板与设置抽屉
.venv\Scripts\python.exe -m prismquant paper --venue binance --strategy alpha_stock_swing  # 启动指定渠道模拟盘
.venv\Scripts\python.exe -m prismquant health                                         # 上线前只读体检
.venv\Scripts\python.exe -m prismquant validate-paper                                 # 检验 3 个月 (90/60 天) 模拟验收
.venv\Scripts\python.exe -m prismquant evolve-report                                  # 生成模拟盘进化归因诊断报告
.venv\Scripts\python.exe -m pytest tests -q                                           # 运行全量自动化测试套件
```

## 研究纪律

新增假设必须先登记再单次运行并如实记录；`research/archive_audits/` 与 `research/pit_factors/` 归档了 H1–H35 历史冻结实验；`holdout/`（2025 年及以后封存数据）严禁读取或触碰。详见 `docs/research/`。
