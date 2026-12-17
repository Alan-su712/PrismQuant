# PrismQuant · Lumen OS 1.5 实盘交易手册与风险须知 (Live Trading Manual)

> **开源免责与风险提示**：PrismQuant（基于 **Lumen OS 1.5**）是本地自托管开源量化研究与交易操作系统。所有资金额度、杠杆倍数与仓位比例均完全由使用者自主评估与设定。系统仅严格按确定性数学模型（Pure-Math CTA × Alpha-X 状态机）与你确认的参数执行委托，**无法消除市场跳空、极端插针、流动性枯竭、交易所宕机、API 限流或策略在未来失效带来的本金损失风险**。请仅投入完全可承受亏损的资金，并坚持先长期模拟浸泡、再小额试跑的纪律。

---

## 一、实盘前置核心原则与硬门禁（v0.34.0）

1. **先浸泡、再过门禁、后小额试跑（M3 上线闸门）**：
   - 所有渠道与策略默认锁定在 **模拟盘（Paper Mode）**，绝不静默发真实委托。
   - 接入实盘前，强烈建议至少连续运行 **30–90 天**模拟盘前向浸泡，并通过终端门禁检查：
     - `pquant soak status` — 检查模拟盘浸泡时长、峰值回撤、成交与漂移记录；
     - `pquant go-live check` — 一次性核验 Crypto 渠道（Binance / Bybit / OKX）密钥权限、风控上限、对账健康度、急停演练与浸泡证据（完整分步操作见 [`GO_LIVE_RUNBOOK.md`](GO_LIVE_RUNBOOK.md)）；
     - `pquant validate-paper` — 校验美股模拟盘 90 日历天 / 60 交易日验收指标。
   - 系统默认给出保守参考额度（如美股/加密默认 `$100`、预测市场单笔默认 `$50`），你可在设置或实盘解锁弹窗中按自身风险承受力自由调整；初次实盘务必先小额核对真实滑点、手续费与账本对账。
2. **最小权限 API（强制规避提币权限）**：
   - 绑定 Binance / Bybit / OKX API 时，**只开启「读取 + 合约/现货交易」**，**严禁开启「提币 / 资金划转 / 万向划转」**，并绑定本机固定出口 IP 白名单。系统会在接入与解锁前自动检测提币权限并拦截高危凭据（如无法远端核验提现权限的渠道默认禁止解锁实盘）。
3. **PrismVault 零信任本地加密与 2FA 保护**：
   - 所有实盘 API Key 与私钥均由本机 `PrismVault`（内层 `scrypt(N=16384, r=8, p=1)` + `AES-256-GCM`，外层 Windows DPAPI / POSIX `PBKDF2-HMAC-SHA256` + `AES-256-GCM`）加密封装，配备手机 Authenticator 动态码（TOTP）与防篡改 HMAC 审计链。
   - 可在「设置 → 安全金库与 MFA」中按需选择 **限时自动封存** 或 **本机永久解封**；请务必将 `.pqkey` 恢复文件离线备份至安全介质，严禁上传公开仓库或云盘。
4. **LLM 物理隔离与毫秒级 `KILL` 急停**：
   - 大模型（Ollama / DeepSeek / OpenAI / Gemini 等）与 MCP AI 客户端在架构上**物理隔绝实盘下单权限**，仅做只读科研复盘与风险摘要；真正控制开平仓与止损的始终是确定性数学与执行状态机。
   - 任何时刻点击顶栏红色 **`KILL`**（或执行 `pquant kill`），都会在毫秒内冻结一切新开仓、强制切回模拟盘并清零内存解密密钥（保留止损/平仓逃生路径）。`TradingRunner` 在最终发单层会二次复核 `KILL_SWITCH`，并配有独立 `<= 1s` 急停巡检器（清零后带退避），加密永续侧则对未成交开仓挂单重试撤单直至终态，同时**严格保留 `reduceOnly` 保护止损单**。
5. **全局硬杠杆天花板（v0.34.0）**：
   - 加密货币永续合约全局硬上限为 **`<= 30x`**（常规默认上限 `20x`；即使显式开启 `allow_high_leverage_sandbox=True` 也硬封顶在 `30x`，历史高倍档位已被永久物理封禁）；
   - 美股 TradFi 杠杆上限 **`<= 10x`**，非盘中/盘外时段自动收紧至 **`<= 3x`**；
   - 凡设定 **`>= 5x`** 固定杠杆时，界面强制弹出高杠杆风险确认弹窗，未经确认禁止保存生效。

---

## 二、三大市场实盘专项说明

### 1. 美股常规证券（Charles Schwab / IBKR / Alpaca / Tradier）
- **默认核心策略（`pure_math_cta`）**：采用纯数学多资产 CTA（Ledoit-Wolf 协方差收缩 + QP 权重优化 + 波动率目标），**无本地 LLM 硬依赖**；防御国债腿（如 `SHY`）在避险切换时豁免单股 2% 仓位上限，避免防线被误裁。
- **嘉信 OAuth 7 天强制续签**：Charles Schwab Refresh Token 每 7 天过期一次；请在过期前通过网页看板「系统设置 → 交易渠道与向导 → Charles Schwab 重新授权」或终端运行 `pquant connect` 刷新，并用 `pquant smoke` 做只读报价校验。
- **日内防抖、杠杆上限与账户交割**：日内策略内置美东 `09:30–09:35` 开盘前 5 分钟防插针观察期与止损冷静期；TradFi 杠杆硬上限 `<= 10x`（盘外时段 `<= 3x`）；请按自身现金/保证金账户可用购买力与 T+1 交割规则合理设置单笔与总资金上限。
- **v0.34.0 美股实盘账本与意图加固（`LiveBroker` / `TradingRunner` / `TradingTerminalService`）**：
  - 下单前先执行 `fsync` 预写订单意图（`PREPARED` / `SUBMITTING` / `UNKNOWN`），并透传原生 `client_order_id`（Alpaca / IBKR / Tradier 原生透传；Schwab 采用本地预写 + 对账确认）；
  - 账本 `_save()` 遇到 `OSError` 时立即执行**内存 + 磁盘双锁**防止失控重发；
  - `sync()` 绝不在 15 秒后静默将 `WORKING`/未知单升级为终态，借助单调递增 `_mutation_seq` + `_inflight_intent_ids` 杜绝并发竞态，严格仅按已确认 `filled` 结算（阻断 `CANCELED, filled=0` 幽灵清仓），自 `fill_detected_at` 起保留 30 秒宽限窗口，且**保护性 `SELL` 平仓豁免由 `BUY` 引发的标的锁定**。

### 2. 加密货币永续合约（Binance / Bybit / OKX 主实盘；统一 7 所协议加固）
- **核心引擎（Pure-Math CTA × Alpha-X v3）**：默认运行 `low_friction_mtf_1h_v3_derivs`（`1h/4h/1d` 柔和多周期合成 + 12h 低频调仓节流 + Bybit V5 / OKX V5 真实资金费率与持仓量自动容灾 + 锯齿震荡市拒开仓）。
- **逐仓隔离、硬杠杆上限与保本赢家加仓**：
  - 强制使用 **逐仓模式（`ISOLATED`）** 隔离单仓风险，全局杠杆硬上限 **`<= 30x`**（默认常规 `<= 20x`，`>= 5x` 弹出固定杠杆风险确认），内置强平安全距离核算、单笔净值风险反推合约张数与服务端 ATR 硬止损；
  - 持仓浮盈达到保本阈值后才允许触发 `+1.80R` 区间内的赢家安全加仓，加仓后实时重算组合强平价与保护止损；高倍杠杆下仍需高度警惕极端插针穿仓与滑点风险。
- **降费与资金费成本**：优先使用 `Maker Post-Only (0.02%)` 降低往返手续费磨损，并计入 8 小时方向性资金费率成本与拥挤度防线。
- **v0.34.0 7 所永续安全加固（Binance / Bybit / OKX / Bitget / GateIO / KuCoin / Hyperliquid）**：
  - 真实挂单查询（含 Bybit 分页查询）与 `KILL_SWITCH` 重试直至终态的开仓挂单撤单，**严格保留 `reduceOnly` 保护止损单**；
  - 确定性 `client_order_id` 预写与超时对账（覆盖 Bitget / GateIO / KuCoin 原生透传；追踪 `-5022` `_R1` 重试后缀，**`NOT_FOUND` 绝不视为未成交终态证明**）；Binance 配备基准增量封顶回滚（baseline-delta capped rollback）；
  - `live_reconcile` 在接口不健康时执行安全降级，补齐 OKX `ct_val` 基础币换算与 `alt_perps` `"quantity"` 字段口径对齐，Bitget 补齐 `reduce_position()` 与逐仓隔离；引入 `pending_reconcile` 占位隔离与 `alpha_x_state_lock` 锁超时 fail-closed 保护。
  - **私有回报与仓位对账边界**：开启 Binance 私有只读 WS 用户数据流与定时 REST 仓位对账时，系统严格按 Hedge/One-Way 仓位键比对并在异常漂移时告警/停机，**只做对账核验，绝不替用户静默补单**（当前仅 Binance / Bybit / OKX 开放 A 级实盘解锁，详见 [`DATA_SOURCES_ZH.md`](DATA_SOURCES_ZH.md)）。

### 3. Polymarket 预测市场（Route A · CLOB L2 + EIP-712）
- **基于实证证伪的慢盘路线**：放弃高逆向选择的 5 分钟快盘现货套利，聚焦 Deribit 期权曲面定价、慢速事件盘 0 费率官方 LP 做市与全腿深度核验组合套利。
- **盘中风控**：内置 CLOB 真实卖盘深度校验、期望值盘中止损截断（`AUTO_MID_EV_CUT`）与连败冷静保护；完成本手册阅读、Vault/2FA 认证与私钥托管后，方可自主解锁并设定单笔上限。

---

## 三、独立下单终端四重实盘安全门

通过顶部导航进入 **「独立交易（Trading Terminal）」** 进行手工下单时，默认锁定为 **模拟盘（Paper）**；v0.34.0 起美股手工实盘委托统一路由至共享 `LiveBroker` 预写账本，杜绝自动化引擎与手工终端账本分裂。切换至 **实盘（Live）** 委托必须依次通过以下四重硬门禁：
1. **全局急停核验**：确认当前未触发 `KILL_SWITCH`；
2. **金库解封核验**：`PrismVault` 已初始化且处于解封状态；
3. **单笔资金硬帽**：订单名义金额不得超过你在风控配置中设定的实盘单笔上限；
4. **手输标的二次确认**：弹窗内需手工键入精确标的代码（如 `BTCUSDT` / `NVDA`）确认后才向券商/交易所发单。

---

## 四、实盘上线前核对清单

- [ ] **运行与网络稳定**：本机关闭自动休眠，出口网络/分域名代理延迟平稳，`pquant health` 全部绿灯。
- [ ] **模拟浸泡与门禁通过**：已完成充分模拟盘前向跟踪，且 `pquant soak status` 与 `pquant go-live check` 无阻断项。
- [ ] **金库与恢复文件完备**：`PrismVault` 已启用、TOTP 校验正常、`.pqkey` 已离线妥善备份且 HMAC 审计链完整。
- [ ] **渠道权限与授权有效**：加密 API 确认无提币权限且绑定 IP 白名单；嘉信 OAuth 令牌在 7 天有效期内且 `pquant smoke` 通过。
- [ ] **资金与风控参数复核**：已在设置中逐项核对美股/加密/预测市场资金上限、最大杠杆、单笔风险比例与日内回撤停机线。
- [ ] **急停与手动平仓演练**：确认熟悉顶栏 `KILL`、`pquant kill` 以及券商/交易所官方 App 手动平仓路径。

---

## 五、实盘异常处置流程 (SOP)

1. **毫秒止血**：立即点击看板右上角红色 **`KILL`** 或在终端执行 `pquant kill`（必要时执行 `pquant service stop` 停止本地守护进程），立即冻结全部自动开仓并清零内存密钥。
2. **原生端兜底核对**：登录 Schwab / IBKR / Binance / Bybit / OKX 官方客户端，逐一核对真实持仓、条件止损单与挂单，必要时在官方端直接手动平仓。
3. **日志与审计排障**：检查 `.runtime/quant_system/logs/` 运行日志、`pquant service logs` 与 `pquant vault --action status` 审计链，定位根因（网络断连、API 限流、令牌过期或仓位漂移）。
4. **双因子安全恢复**：确认隐患彻底排除后，通过看板「恢复」弹窗或终端执行 `pquant resume --totp <6位动态码>` 解除急停；**恢复后系统默认回归安全模拟盘**，需人工再次确认后方可重新启用实盘。
