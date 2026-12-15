# AI Agent & MCP Integration Guide

> **English** | [简体中文](AGENT_INTEGRATION_ZH.md) | [Back to README](../README.md)
>
> **Applies to**: PrismQuant `v0.31.5` (`quant_system/agent_bridge/`)
> **Protocol**: Standard Model Context Protocol (MCP) `2024-11-05` — JSON-RPC 2.0 over `STDIO` (zero heavy third-party MCP SDK dependencies)

---

## 1. Design Philosophy: Human + Agent Co-Driving Under Hard Capital Boundaries

PrismQuant exposes a native **STDIO Model Context Protocol (MCP) Server** (`PrismQuantMCPServer` in `quant_system/agent_bridge/mcp_server.py`) so local AI coding and operations agents can inspect system telemetry, query the pre-registered `0/35` scientific falsification ledger, benchmark hardware, tune non-live parameters, and submit structured live trade proposals.

At the same time, PrismQuant enforces an **unbreakable architectural separation** between AI reasoning and real money:

```text
+-------------------------------+       STDIO (JSON-RPC 2.0)       +-----------------------------------+
|  13 Local LLM Coding / Agents | <------------------------------> |  PrismQuantMCPServer (pquant mcp) |
|  Claude Code / Cursor / Codex |                                  |  Protocol: 2024-11-05               |
|  OpenCode / Antigravity / Pi  |                                  +-----------------+-----------------+
|  OpenClaw / Hermes / DeepSeek |
|  ZCode / WorkBuddy / Qoder /  |
|  Kimi Code                    |
+-------------------------------+                                                    |
                                           +-----------------------------------------+-----------------------------------------+
                                           |                                         |                                         |
                                           v                                         v                                         v
                              [Tier 0: Read-Only Default]              [Tier 1: --allow-paper-write]             [Tier 2: Human-in-the-Loop]
                              - Status & soft warnings                 - Schema-validated param overrides        - TradeProposal -> ProposalQueue
                              - H1-H35 falsification ledger            - Toggle non-core Harness plugins         - Emergency KILL_SWITCH (engage only)
                              - Hardware telemetry & bench             (strategy/risk/alpha_x/hardware/network)  - NEVER places live orders
                              - Plugin list & proposals                                                          - NEVER resumes KILL_SWITCH
                                           |                                         |                                         |
                                           +-----------------------------------------+-----------------------------------------+
                                                                                     |
                                                                                     v
                                                          +-----------------------------------------------------+
                                                          |  TamperEvidentAuditChain (HMAC-SHA256)              |
                                                          |  logs/agent_mcp_audit.jsonl (args_sha256_16 logged) |
                                                          +-----------------------------------------------------+

   HARD ISOLATION BOUNDARY (NEVER CROSSABLE BY ANY AGENT):
   [X] PrismVault / SovereignVault plaintext live API keys (sovereign-vault.pqv)
   [X] 6-Layer Hard Risk Control & Live Order Routing
   [X] Holdout directory (holdout/, 2025+)
```

---

## 2. Launching the Native STDIO MCP Server

### 2.1 Permission Modes

PrismQuant runs strictly **Tier-0 read-only by default**. Write capabilities for non-live configuration require an explicit CLI flag:

```bash
# Default: Tier-0 strictly read-only (tier0_readonly)
pquant mcp
# Equivalent module invocation:
python -m quant_system mcp

# Opt-in Tier-1: allow paper/hardware/network parameter overrides and plugin toggles (tier1_paper_write)
pquant mcp --allow-paper-write

# Tag a custom actor name in the HMAC-SHA256 audit chain (default: "agent:mcp")
pquant mcp --allow-paper-write --actor "agent:claude-code"
```

| CLI Flag | Default | Effect |
| :--- | :--- | :--- |
| *(none)* | `tier0_readonly` | Permits all 6 Tier-0 read-only tools plus Tier-2 `pq_propose_live_action` and `pq_emergency_kill`. Any Tier-1 call returns `PERMISSION_DENIED_TIER1`. |
| `--allow-paper-write` | `False` | Unlocks Tier-1 tools (`pq_update_param_override`, `pq_toggle_plugin`, and Tier-1 plugin-registered MCP tools). Does **not** grant live order execution or vault access. |
| `--actor <name>` | `agent:mcp` | Truncated to 64 characters and recorded on every `AGENT_MCP_TOOL_CALL` audit event and every `TradeProposal`. |

### 2.2 Supported JSON-RPC 2.0 Methods & Built-In MCP Resources

`PrismQuantMCPServer` implements line-delimited JSON-RPC 2.0 over `stdin`/`stdout` with `serverInfo = {"name": "prismquant-mcp", "version": "0.31.5"}`:

- **Methods**: `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`, `resources/list`, `resources/read`.
- **Built-In Read-Only Resources**:
  - `prismquant://research/falsification-ledger` (`application/json`) — Complete H1–H35 pre-registered scientific falsification ledger (`docs/research/falsification_ledger.json`, with packaged fallback).
  - `prismquant://config/parameter-schemas` (`application/json`) — Full declarative `DEVELOPER_PARAM_SPECS` schema for zero-dogma parameter inspection and validation.

---

## 3. Complete Catalog of the 10 Built-In MCP Tools

Every tool carries a fixed safety tier (`0`, `1`, or `2`). External Microkernel Harness plugins enabled by the user may also dynamically register additional MCP tools via `collect_mcp_tools()`, which cannot shadow the 10 reserved built-in names and remain governed by the same tier gates and HMAC audit logging.

### 3.1 Tier 0 — Read-Only Research & Telemetry (Enabled by Default)

| # | Tool Name | Purpose | Input Parameters |
| :---: | :--- | :--- | :--- |
| 1 | `pq_get_system_status` | Read PrismQuant version, `execution_mode`, `live_auto_trade_enabled`, active `venue`, `strategy_mode`, resolved `alpha_x` / `hardware` / `network` parameter groups, parameter `soft_warnings`, `KILL_SWITCH` state, and active `mcp_permissions`. | *(none)* |
| 2 | `pq_query_falsification_ledger` | Query the pre-registered H1–H35 scientific falsification ledger (`0/35` passed across `7,974` trials) before proposing new TradFi hypotheses. | Optional: `hypothesis_id` (e.g. `"H19"`), `family` (e.g. `"causal_machine_learning"`), `max_p_value` (number) |
| 3 | `pq_hardware_telemetry` | Inspect local CPU logical cores, configured thread cap (`max_cpu_ratio`), GPU VRAM free/used budget (safe coexistence alongside local Ollama), available compute backends, and a sample large-task routing decision. | *(none)* |
| 4 | `pq_run_compute_benchmark` | Run a throttled, `HardwareBudgetGovernor`-capped benchmark (Monte Carlo GBM, pairwise distances, RMT covariance denoising) without exhausting local CPU or GPU VRAM. | *(none)* |
| 5 | `pq_list_plugins` | List all built-in and user-installed Microkernel Harness plugins with `plugin_id`, `kind`, declared permissions, `enabled` state, and health status. | *(none)* |
| 6 | `pq_list_proposals` | Inspect Human-in-the-Loop live trade proposals in `.runtime/quant_system/agent_proposals.json`. | Optional: `status` (`"PENDING_HUMAN_APPROVAL"` \| `"APPROVED"` \| `"REJECTED"`) |

### 3.2 Tier 1 — Paper, Hardware & Network Tuning (Requires `--allow-paper-write`)

If the MCP server was started without `--allow-paper-write`, calling either Tier-1 tool returns `{"ok": false, "error": "PERMISSION_DENIED_TIER1", ...}` and logs a `WARNING` event to the HMAC audit chain.

| # | Tool Name | Purpose | Required Input Parameters |
| :---: | :--- | :--- | :--- |
| 7 | `pq_update_param_override` | Update a user-owned runtime parameter override strictly validated against `DEVELOPER_PARAM_SPECS` across `strategy`, `risk`, `alpha_x`, `hardware`, or `network` groups. Re-runs config normalization (`__post_init__`) and returns the `effective_value` plus any resulting `soft_warnings`. Never unlocks live trading or modifies vault/API secrets. | `key` (string, e.g. `"half_risk_r"`, `"max_cpu_ratio"`, `"ws_ping_interval_s"`), `value` (schema-matching value) |
| 8 | `pq_toggle_plugin` | Enable or disable a registered Microkernel Harness plugin in `runtime_config.plugin_overrides`. | `plugin_id` (string), `enabled` (boolean) |

### 3.3 Tier 2 — Permanent Human-in-the-Loop Capital Boundary

Tier-2 tools enforce asymmetric safety: agents can **propose** an action for human review or **engage** an emergency brake, but can **never execute live orders** and can **never clear an active `KILL_SWITCH`**.

| # | Tool Name | Purpose | Input Parameters |
| :---: | :--- | :--- | :--- |
| 9 | `pq_propose_live_action` | Append a structured `TradeProposal` (`prop-<10hex>`, initial status `PENDING_HUMAN_APPROVAL`) to `ProposalQueue`. Always returns `executed: false, requires_human_approval: true`. **Never routes an order to any exchange or broker.** | Required: `symbol`, `side` (`LONG` \| `SHORT` \| `BUY` \| `SELL` \| `CLOSE`), `notional_usd` (`> 0`), `rationale` (max 500 chars). Optional: `venue` (default `"binance"`), `stop_price`, `take_profit_price`. |
| 10 | `pq_emergency_kill` | Immediately activate the global `KILL_SWITCH` (`.runtime/quant_system/KILL_SWITCH`) to block all new exposure across venues while preserving protective `reduceOnly` stop-loss exits. Logs the mandatory reason to the HMAC audit chain. **Agents cannot resume or clear `KILL_SWITCH`.** | Required: `reason` (string) |

---

## 4. One-Click Export for 13 Major AI Clients

`quant_system/agent_bridge/skill_exporter.py` generates ready-to-use client configurations and a universal `SKILL.md` (`prismquant-co-pilot`) for **13 supported AI clients**.

### 4.1 Supported Clients & Generated Artifacts

| Client ID | Target Tool | Generated Config File | Target Config Path | Format |
| :--- | :--- | :--- | :--- | :--- |
| `antigravity` | Antigravity (Google DeepMind) | `antigravity.mcp.json` | `~/.gemini/antigravity/mcp_config.json` | JSON (`mcpServers.prismquant`) |
| `claude-code` | Claude Code (Anthropic CLI) | `claude_code.mcp.json` | `~/.claude.json` · `.mcp.json` | JSON (`mcpServers.prismquant`) |
| `cursor` | Cursor (AI IDE) | `cursor.mcp.json` | `~/.cursor/mcp.json` | JSON (`mcpServers.prismquant`) |
| `codex` | OpenAI Codex CLI | `codex.mcp.toml` | `~/.codex/config.toml` | TOML (`[mcp_servers.prismquant]`) |
| `opencode` | OpenCode CLI | `opencode.mcp.json` | `~/.config/opencode/opencode.json` | JSON (`mcp.prismquant`, `type: "local"`) |
| `openclaw` | OpenClaw | `openclaw.mcp.json` | `~/.openclaw/openclaw.json` · `.openclaw/mcp.json` | JSON (`mcpServers.prismquant`) |
| `hermes` | Hermes | `hermes.mcp.json` | `~/.hermes/mcp.json` · `~/.hermes/config.yaml` | JSON (`mcpServers.prismquant`) |
| `pi` | Pi Agent | `pi.mcp.json` | `.prismquant/agents/pi.mcp.json` | JSON (`servers[]`, `transport: "stdio"`, explicit `safety_tier`) |
| `deepseek-harness` | DeepSeek Harness | `deepseek_harness.mcp.json` | `.prismquant/agents/deepseek_harness.mcp.json` | JSON (`servers[]`, `transport: "stdio"`, explicit `safety_tier`) |
| `zcode` | ZCode (Z.ai Agentic IDE) | `zcode.mcp.json` | `~/.zcode/cli/config.json` · `.zcode/config.json` | JSON (`mcp.servers.prismquant`, `type: "stdio"`) |
| `workbuddy` | WorkBuddy (Tencent AI) | `workbuddy.mcp.json` | `~/.codebuddy.json` · `~/.codebuddy/.mcp.json` | JSON (`mcpServers.prismquant`, `type: "stdio"`) |
| `qoder` | Qoder (Alibaba AI IDE) | `qoder.mcp.json` | `~/.qoder/settings.json` · `.mcp.json` | JSON (`mcpServers.prismquant`) |
| `kimi-code` | Kimi Code (Moonshot CLI) | `kimi_code.mcp.json` | `~/.kimi-code/mcp.json` · `.kimi-code/mcp.json` | JSON (`mcpServers.prismquant`) |

Every export also writes `SKILL.md` containing the `prismquant-co-pilot` guardrails (zero look-ahead / `holdout/` embargo, hardware budget checks before heavy sweeps, and Human-in-the-Loop capital discipline).

### 4.2 Export via CLI (`pquant agent init`)

By default, configurations are exported into `.prismquant/agents/` in strict Tier-0 read-only mode using the active Python interpreter path (`sys.executable`):

```bash
# Export configs for all 13 clients + universal SKILL.md (Tier-0 read-only default)
pquant agent init

# Export only a specific client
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

# Export with Tier-1 --allow-paper-write enabled into a custom directory
pquant agent init --client all --allow-paper-write --out-dir ./my-agent-pack
```

### 4.3 Export & Inspection via Web Dashboard (`Settings -> Agent Hub`)

When running `pquant dashboard` (or `pquant up`) at `http://127.0.0.1:8770`, open **Settings -> Agent Hub**:

- Automatically detects which of the 13 local AI clients are installed (by checking CLI binaries on `PATH` and standard home config directories such as `~/.openclaw`, `~/.hermes`, `~/.codebuddy`, `~/.qoder`, `~/.kimi-code`, `~/.zcode`).
- Previews both **Read-Only (`tier0_readonly`)** and **Paper-Write (`tier1_paper_write`)** config snippets side by side with target config path hints and exports them via `POST /api/agent-hub/export-skill`.
- Provides a built-in **Tier-0 Workbench** (`POST /api/agent-hub/invoke-tool`) that strictly refuses any tool with `tier > 0` (`403 WORKBENCH_READONLY_ONLY`).
- Displays the **Proposal Queue** for human approval/rejection (`POST /api/agent-hub/proposals/decide`) and the 15 most recent entries from `logs/agent_mcp_audit.jsonl`.

### 4.4 Sample Generated Config Snippets

**Antigravity / Claude Code / Cursor / OpenClaw / Hermes / Qoder / Kimi Code** (`antigravity.mcp.json`, `claude_code.mcp.json`, `cursor.mcp.json`, `openclaw.mcp.json`, `hermes.mcp.json`, `qoder.mcp.json`, `kimi_code.mcp.json`):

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

**ZCode (Z.ai Agentic IDE)** (`zcode.mcp.json`, place into `~/.zcode/cli/config.json` or `.zcode/config.json`):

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

**WorkBuddy (Tencent AI)** (`workbuddy.mcp.json`, place into `~/.codebuddy.json` or `~/.codebuddy/.mcp.json`):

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

**OpenCode** (`opencode.mcp.json`):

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

**OpenAI Codex** (`codex.mcp.toml`):

```toml
[mcp_servers.prismquant]
command = "/path/to/venv/bin/python"
args = ["-m", "quant_system", "mcp"]
```

**Pi / DeepSeek Harness** (`pi.mcp.json`, `deepseek_harness.mcp.json`):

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

*(When exported with `--allow-paper-write`, `args` includes `"--allow-paper-write"` and `safety_tier` becomes `"tier1_paper_write"`.)*

---

## 5. Human-in-the-Loop Proposal Queue Lifecycle

`quant_system/agent_bridge/proposal_queue.py` persists the latest 200 proposals atomically to `.runtime/quant_system/agent_proposals.json`.

1. **Agent submits a proposal** via `pq_propose_live_action`:
   ```json
   {
     "venue": "binance",
     "symbol": "BTCUSDT",
     "side": "LONG",
     "notional_usd": 50.0,
     "stop_price": 62500.0,
     "take_profit_price": 68000.0,
     "rationale": "Regime filter bullish, funding neutral, 1.5R stop below prior swing low."
   }
   ```
2. **Queued without execution**: Stored with `status = "PENDING_HUMAN_APPROVAL"`, unique `proposal_id` (`prop-...`), UTC timestamp, and `actor`. No exchange API call is made.
3. **Human inspection & decision**: The human operator reviews the proposal (including `stop_price` and `rationale`) in **Settings -> Agent Hub** and clicks Approve or Reject (`POST /api/agent-hub/proposals/decide`). The decision (`APPROVED` or `REJECTED`, reviewer `"human:dashboard"`, UTC timestamp, and optional review note) is logged as a `HUMAN_PROPOSAL_DECISION` event in the HMAC audit chain.
4. **Independent live execution gates**: Approving a proposal records human review intent; actual real-money execution still requires the operator to explicitly arm live mode through PrismQuant's independent live gates, `PrismVault` / TOTP MFA (if enrolled), API withdrawal-scope audit, and capital caps.

---

## 6. Non-Negotiable Security Red Lines

No prompt, skill file, plugin, or MCP client flag can override these five invariants:

1. **Zero Plaintext Key Access**: No MCP tool or resource exposes `PrismVault` / `SovereignVault` (`sovereign-vault.pqv`), Windows DPAPI (`AQS1`), POSIX `AES-256-GCM` (`PQS2`), Schwab OAuth tokens, or exchange API secrets. Secret storage and DEK unsealing live strictly outside the MCP surface (see [SECURITY.md](../SECURITY.md)).
2. **Zero Direct Live Order Routing**: Neither Tier-0 nor Tier-1 nor Tier-2 MCP tools can instantiate a live order router, bypass the **6-Layer Hard Risk Control** (L1 Hard Gate, L2 7-Lock `FuturesRiskGuard`, L3 Volatility & Regime Gate, L4 Live Position Risk Radar & Survival Discipline, L5 Read-Only AI News Risk Lights, L6 `PrismVault` & Immutable Live Rules), or flip `execution_mode` to `live`.
3. **Asymmetric Emergency Brake**: An agent may engage `KILL_SWITCH` via `pq_emergency_kill` during an anomaly, immediately blocking all new entries while keeping protective `reduceOnly` exits active. Only a human operator can clear `KILL_SWITCH` (via `pquant resume` or Web `POST /api/resume`, requiring TOTP + recovery factor when `SovereignVault` is enrolled).
4. **Tamper-Evident Audit Trail**: Every MCP tool invocation (including denied calls and unknown-tool probes) is appended to `logs/agent_mcp_audit.jsonl` via `TamperEvidentAuditChain` with a chained SHA-256 hash, host-keyed `HMAC-SHA256`, and `args_sha256_16` digest.
5. **Scientific Anti-Lookahead & Plugin Isolation**: Agents following `SKILL.md` must never inspect or probe `holdout/` (`2025+`). User workspace plugins in `.prismquant/plugins/` do not auto-execute unless `PRISMQUANT_TRUST_USER_PLUGINS=1` is explicitly set (see [SANDBOX.md](SANDBOX.md) and [PLUGIN_SECURITY.md](PLUGIN_SECURITY.md)).

---

## 7. Quick Verification (Zero API Keys)

Verify your local MCP server handshake and tool catalog directly from a terminal:

```bash
# 1. Verify JSON-RPC initialize & tools/list over STDIO
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n' | pquant mcp

# 2. Export all 13 client configs + universal SKILL.md (read-only)
pquant agent init --client all
```

---

## Related Documentation

- [Quick Start Guide (`docs/QUICK_START.md`)](QUICK_START.md) · [Quant Beginner Handbook (`docs/QUANT_BEGINNER_GUIDE.md`)](QUANT_BEGINNER_GUIDE.md)
- [Security & PrismVault Architecture (`SECURITY.md`)](../SECURITY.md)
- [Plugin SDK (`docs/PLUGIN_SDK.md`)](PLUGIN_SDK.md) | [Plugin Sandbox (`docs/SANDBOX.md`)](SANDBOX.md) | [Plugin Permissions (`docs/PLUGIN_SECURITY.md`)](PLUGIN_SECURITY.md)
- [Claims & Evidence Ledger (`docs/CLAIMS.md`)](CLAIMS.md)
- [Market Data Sources & Venue Feeds (`docs/DATA_SOURCES.md`)](DATA_SOURCES.md)
- [Disclaimer & Legal Risk Disclosure (`docs/DISCLAIMER.md`)](DISCLAIMER.md)
