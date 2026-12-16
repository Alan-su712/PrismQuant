# Go-Live Runbook（实盘上线操作手册 · v0.32.0）

本手册描述 **PrismQuant / Lumen OS 1.5（`v0.32.0`）** 从纸交易（paper）切换到实盘的完整流程、每日运维动作与回滚方式。目标：任何一次实盘切换都可审计、可复现、可回滚。

> 默认态度：**paper 是默认模式，实盘是显式动作**。任何一步不满足就停下，不要"先跑了再说"。

## 0. 适用范围

- 本手册及 `pquant go-live check`（M3 自动化上线门禁）当前覆盖支持实盘的 **Crypto 加密渠道：Binance / Bybit / OKX**（其余加密交易所为只读或客户端层，禁止实盘）。
- **美股常规证券（Charles Schwab / IBKR，含 90 日历天 / 60 交易日 `pquant validate-paper` 验收与嘉信 OAuth 7 天续签）** 以及 **Polymarket 预测市场（Route A · CLOB L2 + EIP-712）** 的实盘接入、四重下单安全门与验收流程，详见 [`LIVE_TRADING_MANUAL.md`](LIVE_TRADING_MANUAL.md)（英文版：[`LIVE_TRADING_MANUAL_EN.md`](LIVE_TRADING_MANUAL_EN.md)）。
- 本手册不改变交易/风控逻辑，只覆盖上线门禁与运维动作。
- 所有命令在仓库根目录执行（Windows 用 `.\.venv\Scripts\python.exe -m quant_system ...`）。

## 1. 上线前检查（一次性）

### 1.1 密钥与权限

1. 在交易所后台创建 **仅交易权限** 的独立 API key（**禁止开提币/划转**），并绑定 IP 白名单。
2. 写入本地加密金库（不要写进环境变量或 JSON）：
   ```powershell
   pquant vault --action enrollment
   ```
3. 在 `设置 → 执行` 中把 `execution_mode` 切到 `live` 只是"进入候选"，真正下单仍需完成 1.3 的人工确认。

### 1.2 风控参数（硬上限）

| 参数 | 门槛 | 说明 |
|---|---|---|
| `futures_live_capital_cap_usd` | ≤ 100 | 单账户实盘资金上限 |
| `crypto_live_max_dd_stop_pct` | ≤ 20 | 触发熔断的累计回撤 |
| 全局加密永续硬杠杆上限 | **≤ 30x**（常规 ≤ 20x） | 即使开启 `allow_high_leverage_sandbox=True` 仍永久封顶 30x；TradFi ≤ 10x、盘外 ≤ 3x；`>= 5x` 强制弹窗确认 |
| `crypto_reconcile_enabled` | true | 周期持仓对账（默认关闭，实盘前必须开启） |
| `crypto_reconcile_interval_seconds` | ≤ 60 | 对账间隔 |
| `crypto_reconcile_kill_on_critical` | true | 对账发现严重漂移时触发 kill-switch |

### 1.3 纸交易 soak（≥ 30 天）

每天（收盘后）收集一条记录，写入 `.runtime/quant_system/soak/YYYY-MM-DD.json`：

```powershell
# 从纸交易账本自动收集（paper broker 的 ledger.json）
pquant soak collect --ledger .runtime/paper/ledger.json

# 或从自定义 JSON 快照收集（字段：equity/total_equity、trades、positions、drawdown_pct、kill_events）
pquant soak collect --from-json .\daily_snapshot.json

# 查看累计证据
pquant soak status
```

> 定时任务：Windows 任务计划程序 / cron 每天执行一次 `pquant soak collect --ledger ...`；漏收集的一天会被如实计为缺失，不会自动补齐。

### 1.4 上线门禁

```powershell
pquant go-live check              # 人读报告；退出码 0=通过，1=未通过
pquant go-live check --json       # 机读 JSON
```

阻断项（任一不满足即 FAIL）：交易所凭据、人工确认时间、资金/回撤上限、周期对账、kill-switch 演练、30 天 soak 证据。

通过后会写证据快照：`.runtime/quant_system/go_live_evidence/YYYY-MM-DD.json`（含配置 SHA256 与每项检查结果），请随发布附件一并保存。

## 2. 启动与切换

```powershell
# 1) 启动服务（dashboard + paper 角色）
pquant up --port 8770

# 2) 确认服务状态
pquant service status

# 3) 用 go-live 证据复核后，在 设置 → 执行 中完成人工确认并切换
#    （settings 中 execution_mode=live + live_manual_acknowledged_at 记录时间）
```

**切换后 24 小时内保持 `--role paper` 并行观察**（只读看板 + 纸交易对账），确认实盘下单/撤单/止损与本地账本一致，再停止 paper。

## 3. 每日运维（T+0）

1. `pquant service status`：看板/paper 进程存活、重启次数。
2. `pquant soak collect`：记录当日纸交易证据（实盘后仍保留 paper 并行或记录实盘指标）。
3. `pquant channel-doctor --json`：渠道连通性（直连/代理、451 地区码）。
4. `pquant go-live check --json`：门禁状态快照（建议随每日报告归档）。
5. 查看 `.runtime/quant_system/logs/` 与对账事件：`LIVE_POSITION_RECONCILIATION` 是否出现 WARNING。

## 4. 告警与回滚

| 事件 | 动作 |
|---|---|
| kill-switch 触发 | 系统经独立 `<= 1s` 急停监控器与最终发单层复核立即停止新开仓，对加密开仓挂单重试撤单直至终态并**严格保留 `reduceOnly` 保护止损单**；人工核对交易所仓位 vs 本地账本，清理 KILL 文件前必须确认已平仓 |
| 对账严重漂移（GHOST/ORPHAN）或接口不健康 | `live_reconcile` 在不健康状态下安全降级（含 `pending_reconcile` 占位隔离、`alpha_x_state_lock` 锁超时 fail-closed，且绝不将 `NOT_FOUND` 当作未成交终态证明）；停止实盘、导出对账报告、人工在交易所平仓并修正本地账本 |
| 账本写入故障（美股 `LiveBroker._save()` `OSError`） | 系统立即触发内存 + 磁盘双锁定阻止新发单（保护性 `SELL` 平仓豁免 `BUY` 引发的标的锁定）；修复磁盘权限/空间并核对预写意图账本后再恢复 |
| 渠道连续失败（401/451） | 关闭实盘，回退 paper；检查密钥权限/代理节点 |
| 异常回撤 | 系统按 `crypto_live_max_dd_stop_pct` 熔断；人工复核后按 §1.4 重新走门禁 |

回滚到 paper：

```powershell
# 1) 设置 → 执行：execution_mode=paper（或直接改 .runtime/user_config.json 后重启服务）
pquant service stop
pquant up --port 8770
```

## 5. 证据与审计

- 发布产物签名：`pquant verify-release --manifest dist/release_manifest.json --signature dist/release_manifest.sig --artifacts-dir dist`
- 上线证据：`go_live_evidence/*.json`（配置 SHA256 + 检查项）
- soak 证据：`soak/*.json`（逐日可复核）
- 审计链：`.runtime/quant_system/security_audit_chain.jsonl`（HMAC 水线，支持 `audit verify`）

## 6. 明确不做的事

- 不自动把 `execution_mode` 切到 live（必须人工动作）。
- 不替用户保管提币权限密钥。
- 不在门禁未通过时"临时放行"——如需例外，改代码并留下 PR 记录。
