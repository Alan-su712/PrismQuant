# 插件安全模型（Plugin Security Model · v0.35.0）

## 结论先行

PrismQuant 插件**默认不可执行**，执行信任分为三层；任何插件都不得绕过内核 `KILL_SWITCH`、
全局硬杠杆上限（`<= 30x`，TradFi `<= 10x`，非盘中 `<= 3x`）与 Tier 0/1 工具限制
（见 `quant_system/harness/protocols.py`）。

| 来源 | 默认信任 | 说明 |
|---|---|---|
| 内置插件（`register_builtin_plugins`） | 完全信任 | 随仓库代码发布、随主版本审计 |
| 仓库 `plugins/`（workspace_plugins） | 完全信任 | 一等公民代码，走 PR review |
| `entry_points`（pip 安装的插件包） | 完全信任 | 安装即信任；CI 不做沙箱 |
| 工作目录 `.prismquant/plugins/`（user_plugins） | **默认不执行** | 需 `PRISMQUANT_TRUST_USER_PLUGINS=1` |

## 权限清单（最小权限）

用户插件在 `plugin.json` 中声明所需权限，未声明则只获得默认的 `market:read`：

| 权限 | 含义 | 授予方式 |
|---|---|---|
| `market:read` | 读取行情/只读研究 | 默认授予（信任用户插件后） |
| `market:write` | 下单/模拟盘写操作 | `PRISMQUANT_PLUGIN_PERMISSIONS=market:write` |
| `secrets:read` | 读取金库凭据 | 逐项授予，建议永不授予第三方插件 |
| `fs:read` / `fs:write` | 文件读写 | 逐项授予 |
| `network` | 出站网络 | 逐项授予 |
| `process` | 起子进程 | 逐项授予 |
| `hooks:risk` | 注册风控钩子 | 逐项授予，且只能收紧/拒绝，不能放松 |

示例：`PRISMQUANT_PLUGIN_PERMISSIONS=network,market:write pquant dashboard`
`*` 表示授予全部已知权限（仅用于本地开发机，禁止写进生产脚本）。

## 审计

```bash
pquant plugin audit            # 表格：plugin_id / 来源 / trusted / 声明的权限
pquant plugin audit --json     # 机读，CI 可断言 undeclared_permissions 为空
```

加载时还会比对“`plugin.json` 声明”与“运行时 `PluginManifest.permissions`”：
若 manifest 请求了未声明的权限，会记录 warning 并出现在 audit 的 `undeclared_permissions`
（`pquant plugin audit` 以退出码 1 提示）。

## 必须诚实说明的边界

- **主进程默认加载仍为进程内执行**：通过 `loader.py` 直接挂载到主进程的插件与主进程同地址空间运行，权限清单是“声明 + 门禁 + 审计”，不是操作系统沙箱。能写插件目录的本地进程本身已具备同等破坏力——安全边界是“谁能写 `.prismquant/plugins/`”。
- **可选的独立子进程插件沙箱（已落地）**：需要隔离试跑外部插件时，可使用 `pquant plugin sandbox`（`quant_system/harness/plugin_sandbox.py` + `sandbox_worker.py`），在独立子进程中执行合作式 `sys.addaudithook` 能力门禁与超时强杀（详见 [`SANDBOX.md`](SANDBOX.md)）。插件侧真正的 OS 级内核/容器隔离仍属于 v1.0.0 路线图。
- **区分另外两条已加固隔离链路（v0.35.0）**：
  - 自定义 `.py` 策略插件采用 **6 门 AST 静态沙箱审计**（`quant_system/strategy/custom_loader.py`）；
  - Research OS 的 **EDFS 评估器**已独立落地跨平台 OS 级子进程沙箱（Windows AppContainer + Win32 Job Object / POSIX `start_new_session` + `os.killpg` + 零 `pickle` 4 字节 JSON IPC，详见 [`specs/EDFS_SPEC.md`](specs/EDFS_SPEC.md)）。
- 第三方插件上线前必须人工审查；不要把 `PRISMQUANT_TRUST_USER_PLUGINS=1` 写进服务化启动脚本。

## 相关文件

- 加载器：`quant_system/harness/loader.py`（`trust_user_plugins` / `_permission_gate` / `plugin_security_report`）
- 插件子进程沙箱：`quant_system/harness/plugin_sandbox.py`、`quant_system/harness/sandbox_worker.py`（见 [`SANDBOX.md`](SANDBOX.md)）
- 协议：`quant_system/harness/protocols.py`（`PluginManifest.permissions`、`PluginToolSpec` Tier 0/1）
- 测试：`tests/quant_system/test_plugin_permissions.py`、`tests/quant_system/test_plugin_sandbox.py`
