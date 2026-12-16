# PrismQuant Plugin Harness SDK（开放式开发者插件开发手册 · v0.33.0）

PrismQuant（`v0.33.0` · **Lumen OS 1.5**）采用 **Everything-is-a-Plugin 微内核架构**：后续任何开发者无需修改 PrismQuant 核心源码，只需编写独立插件包，就能将自己的 **新策略/因子、风控钩子、K 线/行情数据源、交易所适配器、算力后端，或全新的本地 AI Agent MCP 工具** 无缝接入系统与 Web 看板。

> 若只需编写独立 `.py` 量化策略，亦可在看板直接上传并经过 **6 门 AST 静态沙箱审计**（`quant_system/strategy/custom_loader.py`）接入 5 大核心策略并列运行的自定义策略体系。

---

## 一、3 种零侵入接入方式

1. **项目开放目录热插拔（推荐，开箱即用）**：
   直接将你的插件目录放入项目根 **`plugins/<your_plugin>/`**（含 `plugin.json` + `plugin.py`），在看板「Agent · 插件」中心点击 **重新扫描 `plugins/`** 即可不重启热加载。
2. **本机私有插件目录（不提交 Git）**：
   放入 `.prismquant/plugins/<your_plugin>/` 或 `.prismquant/plugins/<your_plugin>.py`。
3. **独立 Python 第三方包分发（`pip install` 即插即用）**：
   在你自己独立仓库的 `pyproject.toml` 中声明：
   ```toml
   [project.entry-points."prismquant.plugins"]
   my_alpha = "my_prismquant_plugin:register_plugins"
   ```
   用户 `pip install my-prismquant-plugin` 后，PrismQuant 启动时自动发现并挂载。

---

## 二、5 分钟造出你的第一个插件

### 方式 A：看板一键生成脚手架
打开 `http://127.0.0.1:8770/` → 点击顶栏 **`Agent · 插件`** → 在「Harness 插件生态中心」填入插件名、选择类型（如 `agent_channel` / `risk_hook` / `strategy_operator`），点击 **生成插件脚手架**，系统会在 `plugins/<name>/` 自动生成完整代码并立即热加载上架。

### 方式 B：CLI 一键生成、审计与沙箱试跑
```bash
pquant plugin scaffold my_signal --kind strategy_operator
pquant plugin audit                                                     # 审计来源、信任层级与权限声明
pquant plugin sandbox --path plugins/my_signal --method health          # 在独立子进程沙箱中试跑验证
```

### 标准目录结构
```text
plugins/my_plugin/
├── plugin.json   # 插件元数据声明（id, name, version, kind, entry, author, description）
├── plugin.py     # 实现 PrismPlugin 子类并导出 register_plugins(registry)
└── README.md     # 插件说明文档
```

---

## 三、6 大核心扩展点协议 (`PluginKind`)

| `kind` | 用途 | 关键可覆写方法 |
|---|---|---|
| `strategy_operator` | 自定义因子、数学算子或选股权重引擎 | `compute_signal(context) -> dict` |
| `risk_hook` | 自定义风控拦截或动态缩仓（**只允许放行/收紧/拒单，物理禁止绕过内核 `KILL_SWITCH`**） | `evaluate_risk(intent) -> RiskHookDecision` |
| `agent_channel` | 为 `pquant agent init` 支持的 13 家本地 AI Agent MCP 客户端（Antigravity / Claude Code / Cursor / Codex / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / Qoder / Kimi Code）动态注册新 MCP 工具 | `register_mcp_tools() -> list[PluginToolSpec]` |
| `data_feed` | 自定义行情/K 线/另类数据源 | `on_load(ctx)`, `health()` |
| `venue_adapter` | 新增券商或交易所适配器 | `on_load(ctx)`, `health()` |
| `compute_backend` | 自定义 GPU/CPU/分布式加速后端 | `on_load(ctx)`, `health()` |

---

## 四、安全红线（内核永不妥协的 3 条铁律）

1. **故障隔离与最小权限**：单个外部插件加载抛异常时自动隔离并停用，绝不拖垮主内核与看板；用户插件默认不执行，支持 `pquant plugin audit` 审计与 `pquant plugin sandbox` 独立子进程试跑（详见 [`PLUGIN_SECURITY.md`](PLUGIN_SECURITY.md) 与 [`SANDBOX.md`](SANDBOX.md)）；
2. **风控单向收紧**：`risk_hook` 插件的 `size_scale` 强制约束在 `[0.0, 1.0]`，且内核 `KILL_SWITCH` 与全局硬杠杆上限（`<= 30x`，TradFi `<= 10x`，非盘中 `<= 3x`）具有最高优先级；
3. **MCP 工具权限边界**：外部插件动态注册的 `PluginToolSpec` 仅允许 `tier=0`（只读研投）或 `tier=1`（模拟盘调参），严禁绕过人类审批与 PrismVault MFA 直接触发实盘下单。

> 参考项目内置的两个完整示范插件：[`plugins/example_volatility_guard/`](../plugins/example_volatility_guard/) 与 [`plugins/example_agent_market_brief/`](../plugins/example_agent_market_brief/)。
