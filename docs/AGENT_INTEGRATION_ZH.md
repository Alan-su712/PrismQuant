# Agent 接入指南（AI Agent & MCP Integration）

> [English](AGENT_INTEGRATION.md) | **简体中文** | [返回中文主页](../README_ZH_CN.md)
>
> **适用版本**：PrismQuant `v0.35.0`（核心实现位于 `quant_system/agent_bridge/`）
> **通信协议**：标准 Model Context Protocol（MCP）`2024-11-05` — 基于 `STDIO` 的 JSON-RPC 2.0（零重依赖纯标准库实现）

---

## 1. 设计理念：人机共驾与不可逾越的资金红线

PrismQuant 原生内置标准 **STDIO MCP Server**（`quant_system/agent_bridge/mcp_server.py` 中的 `PrismQuantMCPServer`），让本地主流 AI 编程与运维 Agent 可以直接读取系统状态、检索 `0/35` 科学证伪账本、探测本机 CPU/GPU 显存水位、在安全边界内调校非实盘参数，并提交结构化交易提案。

与此同时，PrismQuant 在架构层面对 **AI 推理** 与 **真实资金执行** 实施永久硬隔离：

```text
+-------------------------------+       STDIO (JSON-RPC 2.0)       +-----------------------------------+
|  13 大本地 LLM大模型 Agent     | <------------------------------> |  PrismQuantMCPServer (pquant mcp) |
|  Claude Code / Cursor / Codex |                                  |  协议版本：2024-11-05               |
|  OpenCode / Antigravity / Pi  |                                  +-----------------+-----------------+
|  OpenClaw / Hermes / DeepSeek |
|  ZCode / WorkBuddy / Qoder /  |
|  Kimi Code                    |
+-------------------------------+                                                    |
                                           +-----------------------------------------+-----------------------------------------+
                                           |                                         |                                         |
                                           v                                         v                                         v
                              [Tier 0：默认严格只读]                    [Tier 1：需 --allow-paper-write]          [Tier 2：永久 Human-in-the-Loop]
                              - 系统状态与参数软告警                    - 按 Schema 调校非实盘参数                - 提交待审批 TradeProposal 提案
                              - H1–H35 证伪账本检索                    - 热启停 Harness 非核心插件              - 触发全局 KILL_SWITCH 紧急刹车
                              - CPU / GPU 显存遥测与基准                （strategy/risk/alpha_x/hardware/network）- 绝不直接下单，绝不可解除急停
                              - 插件目录与提案队列查询
                                           |                                         |                                         |
                                           +-----------------------------------------+-----------------------------------------+
                                                                                     |
                                                                                     v
                                                          +-----------------------------------------------------+
                                                          |  TamperEvidentAuditChain（HMAC-SHA256 防篡改审计链）  |
                                                          |  logs/agent_mcp_audit.jsonl（含 args_sha256_16 摘要）|
                                                          +-----------------------------------------------------+

   任何 Agent 永久无法跨越的硬隔离边界：
   [X] 严禁读取 PrismVault / SovereignVault（sovereign-vault.pqv）中的任何明文实盘密钥
   [X] 严禁绕过 6 层硬风控直接路由实盘委托
   [X] 严禁读取或探测封存留出目录 holdout/（2025+）
```

---

## 2. 启动原生 STDIO MCP Server

### 2.1 启动命令与权限模式

PrismQuant MCP Server 默认以 **Tier-0 严格只读模式（`tier0_readonly`）** 启动；如需允许 Agent 调校模拟盘、硬件配额或网络参数，必须显式传入 `--allow-paper-write`：

```bash
# 默认：Tier-0 严格只读（tier0_readonly）
pquant mcp
# 等价模块启动方式：
python -m quant_system mcp

# 显式开启 Tier-1：允许修改模拟盘 / 硬件 / 网络非实盘参数与启停插件（tier1_paper_write）
pquant mcp --allow-paper-write

# 自定义写入 HMAC 审计链与提案队列的 Agent 标识名（默认 "agent:mcp"）
pquant mcp --allow-paper-write --actor "agent:claude-code"
```

| CLI 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| *(无参数)* | `tier0_readonly` | 允许全部 6 个 Tier-0 只读工具，以及 Tier-2 提案提交与急停刹车。任何 Tier-1 写入调用均被拒绝并返回 `PERMISSION_DENIED_TIER1`。 |
| `--allow-paper-write` | `False` | 解锁 Tier-1 工具（`pq_update_param_override`、`pq_toggle_plugin` 以及插件注册的 Tier-1 扩展工具）。**不会**授予实盘下单或密钥读取权限。 |
| `--actor <name>` | `agent:mcp` | 截断至 64 字符，写入每条 `AGENT_MCP_TOOL_CALL` 审计事件与每条 `TradeProposal` 记录。 |

### 2.2 支持的 JSON-RPC 2.0 方法与只读 Resources

`PrismQuantMCPServer` 通过标准 `stdin`/`stdout` 处理逐行 JSON-RPC 2.0 消息（`serverInfo = {"name": "prismquant-mcp", "version": "0.35.0"}`）：

- **支持的方法**：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`、`resources/list`、`resources/read`。
- **内置 2 项只读 MCP Resources**：
  - `prismquant://research/falsification-ledger`（`application/json`）：完整的 H1–H35 预注册科学证伪账本（优先读取仓库 `docs/research/falsification_ledger.json`，缺省回退内置打包副本）。
  - `prismquant://config/parameter-schemas`（`application/json`）：完整的声明式参数规范表 `DEVELOPER_PARAM_SPECS`，供 Agent 精准校验参数范围与默认值。

---

## 3. 完整 10 个内置 MCP 工具与三级权限矩阵

除下述 10 个核心内置工具外，用户已启用的微内核 Harness 外部插件还可通过 `collect_mcp_tools()` 动态注册扩展 MCP 工具；外部工具严禁覆盖内置保留工具名，并同样受 Tier 权限门禁与 HMAC 审计链约束。

### 3.1 Tier 0 — 严格只读（默认开启）

| 序号 | 工具名 | 功能说明 | 入参说明 |
| :---: | :--- | :--- | :--- |
| 1 | `pq_get_system_status` | 读取 PrismQuant 版本、`execution_mode`、`live_auto_trade_enabled`、当前 `venue` 与 `strategy_mode`、生效的 `alpha_x`/`hardware`/`network` 参数组、参数软告警（`soft_warnings`）、`KILL_SWITCH` 状态及当前 `mcp_permissions`。 | *(无)* |
| 2 | `pq_query_falsification_ledger` | 检索预注册 H1–H35 科学证伪账本（`0/35` 通过、累计 `7,974` 次试验），防止 Agent 重复提出已被证伪的美股传统策略。 | 可选：`hypothesis_id`（如 `"H19"`）、`family`（如 `"causal_machine_learning"`）、`max_p_value`（数值上限） |
| 3 | `pq_hardware_telemetry` | 探测本机 CPU 逻辑核数、允许线程上限（`max_cpu_ratio`）、GPU VRAM 空闲/已用显存水位（保护与本机 Ollama 等模型共存不爆显存）、可用算力后端及大任务路由示例。 | *(无)* |
| 4 | `pq_run_compute_benchmark` | 在 `HardwareBudgetGovernor` 节流阀保护下执行本地软硬件加速基准（Monte Carlo GBM、成对距离计算、RMT 协方差矩阵去噪），避免打满 CPU 或挤爆显存。 | *(无)* |
| 5 | `pq_list_plugins` | 列出所有内置及用户工作区已加载的微内核 Harness 插件，包含 `plugin_id`、类型（`kind`）、声明权限、启停状态与健康检查结果。 | *(无)* |
| 6 | `pq_list_proposals` | 查询人机审批队列（`.runtime/quant_system/agent_proposals.json`）中的待审核或已裁决提案。 | 可选：`status`（`"PENDING_HUMAN_APPROVAL"` \| `"APPROVED"` \| `"REJECTED"`） |

### 3.2 Tier 1 — 非实盘参数调校与插件启停（需显式 `--allow-paper-write`）

若未携带 `--allow-paper-write` 启动服务，调用任一 Tier-1 工具都会直接返回 `{"ok": false, "error": "PERMISSION_DENIED_TIER1", ...}`，并向审计链记录一条 `WARNING` 拒绝事件。

| 序号 | 工具名 | 功能说明 | 必填入参 |
| :---: | :--- | :--- | :--- |
| 7 | `pq_update_param_override` | 按 `DEVELOPER_PARAM_SPECS` 严格校验并更新 `strategy`、`risk`、`alpha_x`、`hardware` 或 `network` 组的用户运行时参数覆写，重新执行配置规范化后返回 `effective_value` 与 `soft_warnings`。绝不解锁实盘模式，也无法触碰任何密钥字段。 | `key`（如 `"half_risk_r"`、`"max_cpu_ratio"`、`"ws_ping_interval_s"`）、`value`（匹配 Schema 类型的值） |
| 8 | `pq_toggle_plugin` | 在 `runtime_config.plugin_overrides` 中热启用或停用指定 Harness 插件。 | `plugin_id`（字符串）、`enabled`（布尔值） |

### 3.3 Tier 2 — 永久 Human-in-the-Loop 实盘安全红线

Tier-2 采用严格的**非对称安全设计**：Agent 可以**提交待人工审核的提案**，或在发现危机时**单向拉闸急停**，但**永远不能直接发送实盘委托，也永远不能自行解除 `KILL_SWITCH`**。

| 序号 | 工具名 | 功能说明 | 入参说明 |
| :---: | :--- | :--- | :--- |
| 9 | `pq_propose_live_action` | 向 `ProposalQueue` 写入一条结构化实盘/研究交易提案（编号 `prop-<10hex>`，初始状态 `PENDING_HUMAN_APPROVAL`）。固定返回 `executed: false, requires_human_approval: true`，**绝不向任何券商或交易所直接下单**。 | 必填：`symbol`、`side`（`LONG` \| `SHORT` \| `BUY` \| `SELL` \| `CLOSE`）、`notional_usd`（`> 0`）、`rationale`（限 500 字符）；可选：`venue`（默认 `"binance"`）、`stop_price`、`take_profit_price` |
| 10 | `pq_emergency_kill` | 在异常危机时立即激活全局 `KILL_SWITCH`（`.runtime/quant_system/KILL_SWITCH`），阻断所有渠道的新开仓委托，同时**保留保护性 `reduceOnly` 止损平仓通道**。必填原因会写入 HMAC 审计链，且 **Agent 无法解除急停**。 | 必填：`reason`（字符串，记录至审计链） |

---

## 4. 13 大 AI 客户端一键配置导出

`quant_system/agent_bridge/skill_exporter.py` 支持为当前主流的 **13 大 AI 编程/运行客户端**一键生成对应格式（JSON / TOML）的 MCP 配置文件，并自动附带通用技能指令文件 `SKILL.md`（`prismquant-co-pilot`）。

### 4.1 支持客户端与生成文件对照表

| 客户端标识（`--client`） | 对应产品 | 自动生成配置文件 | 目标配置路径 | 配置格式 |
| :--- | :--- | :--- | :--- | :--- |
| `antigravity` | Antigravity（Google DeepMind） | `antigravity.mcp.json` | `~/.gemini/antigravity/mcp_config.json` | JSON（`mcpServers.prismquant`） |
| `claude-code` | Claude Code（Anthropic CLI） | `claude_code.mcp.json` | `~/.claude.json` · `.mcp.json` | JSON（`mcpServers.prismquant`） |
| `cursor` | Cursor（AI IDE） | `cursor.mcp.json` | `~/.cursor/mcp.json` | JSON（`mcpServers.prismquant`） |
| `codex` | OpenAI Codex CLI | `codex.mcp.toml` | `~/.codex/config.toml` | TOML（`[mcp_servers.prismquant]`） |
| `opencode` | OpenCode CLI | `opencode.mcp.json` | `~/.config/opencode/opencode.json` | JSON（`mcp.prismquant`，`type: "local"`） |
| `openclaw` | OpenClaw | `openclaw.mcp.json` | `~/.openclaw/openclaw.json` · `.openclaw/mcp.json` | JSON（`mcpServers.prismquant`） |
| `hermes` | Hermes | `hermes.mcp.json` | `~/.hermes/mcp.json` · `~/.hermes/config.yaml` | JSON（`mcpServers.prismquant`） |
| `pi` | Pi Agent | `pi.mcp.json` | `.prismquant/agents/pi.mcp.json` | JSON（`servers[]`，`transport: "stdio"`，含显式 `safety_tier`） |
| `deepseek-harness` | DeepSeek Harness | `deepseek_harness.mcp.json` | `.prismquant/agents/deepseek_harness.mcp.json` | JSON（`servers[]`，`transport: "stdio"`，含显式 `safety_tier`） |
| `zcode` | ZCode（Z.ai Agentic IDE） | `zcode.mcp.json` | `~/.zcode/cli/config.json` · `.zcode/config.json` | JSON（`mcp.servers.prismquant`，`type: "stdio"`） |
| `workbuddy` | WorkBuddy（腾讯 AI） | `workbuddy.mcp.json` | `~/.codebuddy.json` · `~/.codebuddy/.mcp.json` | JSON（`mcpServers.prismquant`，`type: "stdio"`） |
| `qoder` | Qoder（阿里 AI IDE） | `qoder.mcp.json` | `~/.qoder/settings.json` · `.mcp.json` | JSON（`mcpServers.prismquant`） |
| `kimi-code` | Kimi Code（月之暗面 CLI） | `kimi_code.mcp.json` | `~/.kimi-code/mcp.json` · `.kimi-code/mcp.json` | JSON（`mcpServers.prismquant`） |

每次导出都会同步写入通用 `SKILL.md`，向 Agent 注入三条核心铁律：禁止碰触 `holdout/`（`2025+`）与无视 0/35 证伪记录；重算任务前必须先调 `pq_hardware_telemetry` 尊重显存与 CPU 配额；真钱动作只能走 `pq_propose_live_action` 或 `pq_emergency_kill`。

### 4.2 命令行一键导出（`pquant agent init`）

默认输出目录为当前工作区下的 `.prismquant/agents/`，使用当前激活的 Python 解释器路径（`sys.executable`），并默认生成只读（`tier0_readonly`）配置：

```bash
# 一次性导出全部 13 大客户端配置 + 通用 SKILL.md（默认只读模式）
pquant agent init

# 按需单独导出指定客户端
pquant agent init --client antigravity
pquant agent init --client claude-code
pquant agent init --client cursor
pquant agent init --client codex
pquant agent init --client opencode
pquant agent init --client openclaw
pquant agent init --client hermes
pquant agent init --client pi
pquant agent init --client deepseek-harness
pquant agent init --client zcode
pquant agent init --client workbuddy
pquant agent init --client qoder
pquant agent init --client kimi-code

# 导出带 --allow-paper-write 权限的配置到自定义目录
pquant agent init --client all --allow-paper-write --out-dir ./my-agent-pack
```

### 4.3 网页看板导出与管理（设置 → Agent Hub）

启动本机看板（`pquant dashboard` 或 `pquant up`，默认 `http://127.0.0.1:8770`）后，进入 **「设置 → Agent Hub」**：

- 自动检测本机已安装的 13 大客户端（同时探测 `PATH` 可执行命令与本机配置目录，如 `~/.openclaw`、`~/.hermes`、`~/.codebuddy`、`~/.qoder`、`~/.kimi-code`、`~/.zcode`）；
- 并排预览 **只读模式（`tier0_readonly`）** 与 **模拟盘写模式（`tier1_paper_write`）** 配置代码与目标配置路径提示，点击即可通过 `POST /api/agent-hub/export-skill` 一键落盘；
- 内置 **工具试跑台**（`POST /api/agent-hub/invoke-tool`），后端硬编码限制**仅允许试跑 Tier-0 只读工具**（调用 Tier-1/2 返回 `403 WORKBENCH_READONLY_ONLY`）；
- 提供 **实盘提案审批面板**（`POST /api/agent-hub/proposals/decide`）与最近 15 条 `agent_mcp_audit.jsonl` 审计日志实时查看。

### 4.4 生成配置文件示例

**Antigravity / Claude Code / Cursor / OpenClaw / Hermes / Qoder / Kimi Code**（`antigravity.mcp.json`、`claude_code.mcp.json`、`cursor.mcp.json`、`openclaw.mcp.json`、`hermes.mcp.json`、`qoder.mcp.json`、`kimi_code.mcp.json`）：

```json
{
  "mcpServers": {
    "prismquant": {
      "command": "/path/to/venv/bin/python",
      "args": ["-m", "quant_system", "mcp"],
      "env": {
        "PYTHONUNBUFFERED": "1"
      }
    }
  }
}
```

**ZCode（Z.ai Agentic IDE）**（`zcode.mcp.json`，合并入 `~/.zcode/cli/config.json` 或 `.zcode/config.json`）：

```json
{
  "mcp": {
    "servers": {
      "prismquant": {
        "type": "stdio",
        "command": "/path/to/venv/bin/python",
        "args": ["-m", "quant_system", "mcp"],
        "env": {
          "PYTHONUNBUFFERED": "1"
        }
      }
    }
  }
}
```

**WorkBuddy（腾讯 AI）**（`workbuddy.mcp.json`，合并入 `~/.codebuddy.json` 或 `~/.codebuddy/.mcp.json`）：

```json
{
  "mcpServers": {
    "prismquant": {
      "type": "stdio",
      "command": "/path/to/venv/bin/python",
      "args": ["-m", "quant_system", "mcp"],
      "env": {
        "PYTHONUNBUFFERED": "1"
      }
    }
  }
}
```

**OpenCode**（`opencode.mcp.json`）：

```json
{
  "mcp": {
    "prismquant": {
      "type": "local",
      "command": ["/path/to/venv/bin/python", "-m", "quant_system", "mcp"],
      "enabled": true
    }
  }
}
```

**OpenAI Codex**（`codex.mcp.toml`）：

```toml
[mcp_servers.prismquant]
command = "/path/to/venv/bin/python"
args = ["-m", "quant_system", "mcp"]
```

**Pi / DeepSeek Harness**（`pi.mcp.json`、`deepseek_harness.mcp.json`）：

```json
{
  "servers": [
    {
      "id": "prismquant",
      "transport": "stdio",
      "command": "/path/to/venv/bin/python",
      "args": ["-m", "quant_system", "mcp"],
      "safety_tier": "tier0_readonly"
    }
  ]
}
```

*（当传入 `--allow-paper-write` 导出时，`args` 会附加 `"--allow-paper-write"`，同时 `safety_tier` 变为 `"tier1_paper_write"`。）*

---

## 5. 人机审批提案队列（Proposal Queue）工作流

`quant_system/agent_bridge/proposal_queue.py` 将最近 200 条提案以原子写入方式持久化在 `.runtime/quant_system/agent_proposals.json`：

1. **Agent 提交结构化提案**：调用 `pq_propose_live_action`，明确填写 `symbol`、`side`、`notional_usd`、`stop_price`（建议必填）、`take_profit_price`（可选）与 `rationale`（逻辑依据）。
2. **仅入队、零执行**：系统分配 `prop-<10hex>` 编号并将状态置为 `PENDING_HUMAN_APPROVAL`，绝不向任何券商/交易所发包。
3. **人类二次确认**：操作者在看板 **「设置 → Agent Hub」** 审阅提案细节，点击批准或驳回（`POST /api/agent-hub/proposals/decide`），审批人（`human:dashboard`）、审批时间与备注会同步写入 `agent_mcp_audit.jsonl`（事件类型 `HUMAN_PROPOSAL_DECISION`）。
4. **独立实盘门禁不受影响**：批准提案仅代表人类确认了研究/交易意图；真实资金执行仍完全受限于 PrismQuant 独立的实盘解锁流程、`PrismVault` / TOTP MFA（若已启用）、交易所 API 提现权限红灯审计以及资金上限硬门禁。

---

## 6. 不可逾越的安全铁律

任何提示词、外部技能文档、插件或命令行参数都**无法**突破以下五条底层安全红线：

1. **绝不暴露明文实盘密钥**：所有 MCP 工具与 Resource 均不接触 `PrismVault` / `SovereignVault`（`sovereign-vault.pqv`）、Windows DPAPI（`AQS1`）、POSIX `AES-256-GCM`（`PQS2`）、Schwab OAuth 令牌或任意交易所 API Secret。详见 [SECURITY.md](../SECURITY.md)。
2. **绝不绕过 6 层硬风控直接下单**：MCP 层未绑定任何实盘订单路由器，无法绕开 PrismQuant 六层纵深风控（L1 硬门禁、L2 加密合约 7 锁 `FuturesRiskGuard`、L3 波动率与体制守门、L4 实盘持仓风控雷达与生存纪律、L5 只读 AI 新闻风险红绿灯、L6 `PrismVault` 零信任金库与不可变实盘红线），也无法将 `execution_mode` 切换为 `live`。
3. **急停单向不可自解**：Agent 只能通过 `pq_emergency_kill` 触发全局 `KILL_SWITCH`（阻断新开仓、保留保护性 `reduceOnly` 止损出场），永远无权解除急停；解除必须由人类通过 `pquant resume` 或看板人工操作（若已注册金库则强制校验 TOTP 与恢复因子）。
4. **全量防篡改审计**：每次工具调用（包括越权拦截与未知工具试探）都会计算入参摘要 `args_sha256_16`，通过 `TamperEvidentAuditChain` 附带链式 SHA-256 与主机密钥 `HMAC-SHA256` 写入 `logs/agent_mcp_audit.jsonl`。
5. **科学防前视与插件沙箱隔离**：Agent 严禁读取或探测 `holdout/`（`2025+`）；工作区 `.prismquant/plugins/` 下的用户插件默认不自动执行，除非显式设置环境变量 `PRISMQUANT_TRUST_USER_PLUGINS=1`（详见 [SANDBOX.md](SANDBOX.md) 与 [PLUGIN_SECURITY.md](PLUGIN_SECURITY.md)）。

---

## 7. 零密钥快速自检

可在终端中直接发送 JSON-RPC 帧验证本机 STDIO MCP Server 握手与工具列表：

```bash
# 1. 验证 STDIO JSON-RPC 握手与工具清单
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n' | pquant mcp

# 2. 一键导出全部 13 客户端配置与通用 SKILL.md（只读模式）
pquant agent init --client all
```

---

## 相关文档

- [快速开始指南 (`docs/QUICK_START_ZH.md`)](QUICK_START_ZH.md) · [新手量化知识科普手册 (`docs/QUANT_BEGINNER_GUIDE.md`)](QUANT_BEGINNER_GUIDE.md)
- [安全架构与 PrismVault (`SECURITY.md`)](../SECURITY.md)
- [插件开发手册 (`docs/PLUGIN_SDK.md`)](PLUGIN_SDK.md) | [插件沙箱 (`docs/SANDBOX.md`)](SANDBOX.md) | [插件权限模型 (`docs/PLUGIN_SECURITY.md`)](PLUGIN_SECURITY.md)
- [宣称与证据对照表 (`docs/CLAIMS_ZH.md`)](CLAIMS_ZH.md)
- [数据源接入指南 (`docs/DATA_SOURCES_ZH.md`)](DATA_SOURCES_ZH.md)
- [免责声明与法律风险告知 (`docs/DISCLAIMER_ZH.md`)](DISCLAIMER_ZH.md)
