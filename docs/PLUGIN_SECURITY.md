# 插件安全模型（Plugin Security Model）

## 结论先行

PrismQuant 插件**默认不可执行**，执行信任分为三层；任何插件都不得绕过内核 KILL_SWITCH、风控上限
与 Tier 0/1 工具限制（见 `quant_system/harness/protocols.py`）。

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

- **进程内执行**：插件代码仍与主进程同地址空间运行，权限清单是“声明 + 门禁 + 审计”，
  不是操作系统沙箱。能写插件目录的本地进程本身已具备同等破坏力——安全边界是“谁能写
  `.prismquant/plugins/`”。
- **真正的进程隔离**（插件子进程 + IPC + seccomp/Job Object）在 `ROADMAP.md` 的 v1.0.0 里程碑，
  完成后本文件会更新为“沙箱模型”。
- 第三方插件上线前必须人工审查；不要把 `PRISMQUANT_TRUST_USER_PLUGINS=1` 写进服务化启动脚本。

## 相关文件

- 加载器：`quant_system/harness/loader.py`（`trust_user_plugins` / `_permission_gate` / `plugin_security_report`）
- 协议：`quant_system/harness/protocols.py`（`PluginManifest.permissions`、`PluginToolSpec` Tier 0/1）
- 测试：`tests/quant_system/test_plugin_permissions.py`
