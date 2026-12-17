# 插件沙箱（M2）与沙箱边界说明（v0.34.0）

> 目标：把外部插件放进**独立子进程**运行，父进程按权限清单放行能力，
> 单次调用有超时、崩溃不拖垮主进程。本文档描述的**插件沙箱（`plugin_sandbox.py`）**
> 仍是“进程隔离 + 合作式审计钩子”，**不是**操作系统级沙箱（插件侧的内核/容器隔离仍属 v1.0.0 路线图）。
>
> **v0.34.0 双沙箱边界区分**：Research OS 的 **EDFS 评估器隔离沙箱**（`quant_system/research_os/edfs/sandbox.py`）
> 已独立落地 OS 级进程隔离——Windows 上采用 **AppContainer + Win32 Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）**
> 与 6 句柄零泄漏清理、Base64 引导及 `0.5s` 关闭看门狗；Linux/macOS 上采用 **POSIX 隔离进程组（`start_new_session` + `os.killpg`）**
> 与只读快照，全链路 4 字节长度前缀严格 JSON IPC（零 `pickle`）并配 36 项安全回归测试（详见 [`specs/EDFS_SPEC.md`](specs/EDFS_SPEC.md)）。
> 请勿将 EDFS 评估器 OS 级沙箱的能力外推宣称为本文档所述插件沙箱的能力。

## 1. 架构

```
Dashboard / MCP / CLI
        │  call(method, params)（行分隔 JSON）
        ▼
PluginSandbox（父进程）  ──spawn──▶  sandbox_worker（子进程）
   │  host_call（按权限校验）           ├─ 预加载受信任协议模块
   │  ◀───────────────────────────────┤  ├─ 注入 registry/sandbox_api 垫片
   │                                  │  ├─ 安装 sys.addaudithook 门禁
   │                                  │  └─ 加载 <plugin_dir>/plugin.py
   └─ 超时/崩溃：kill worker → 明确错误
```

- 协议：`ready` / `call` / `result` / `error` / `host_call` / `host_result` / `shutdown`，
  `PROTOCOL_VERSION = 1`；插件 `print` 被重定向到 stderr，stdout 只走协议帧。
- 父进程侧：`quant_system/harness/plugin_sandbox.py`；子进程侧：`quant_system/harness/sandbox_worker.py`。

## 2. 权限清单

| 权限 | 含义 | 强制方式 |
|---|---|---|
| `market:read` | 读取行情/研究数据（通过宿主通道） | 默认授予用户插件；直接读文件仍需 `fs:read` |
| `market:write` | 写行情/研究数据 | 仅显式声明 + 宿主手动授权 |
| `secrets:read` | 读取金库凭据 | 只有宿主 `secrets.get` 通道会校验；worker 无凭据副本 |
| `fs:read` / `fs:write` | 读写应用目录文件 | 审计钩子 `open`；写还要求路径在 `app_dir` 内 |
| `network` | 出网 | 审计钩子 `socket.connect/getaddrinfo/bind` |
| `process` | 启动子进程 | 审计钩子 `subprocess.Popen` / `os.system/exec/spawn` |
| `hooks:risk` | 风险链钩子 | 注册时由内核校验 |

规则：

1. `plugin.json` 的 `permissions` 是**声明上限**；运行时授权必须 ⊆ 声明，否则拒绝。
2. 未知权限名直接拒绝（`KNOWN_PLUGIN_PERMISSIONS` 白名单）。
3. 未授权能力：插件代码抛 `PermissionError`；宿主 `host_call` 返回错误帧。
4. 插件目录内读取自身代码/资源始终允许（否则模块无法加载）。
5. 插件必须通过 `plugin.json` 声明权限；**沙箱 CLI 只授予显式 `--permissions`**。

## 3. 宿主能力（host_call）

| 方法 | 必需权限 | 说明 |
|---|---|---|
| `clock.now` | 无 | 返回 UTC 时间（不暴露本地时区/路径） |
| `audit.log` | 无 | 写入 worker stderr 日志（供审计） |
| `secrets.get` | `secrets:read` | 宿主侧注入金库检索函数；默认拒绝（未配置 provider） |
| `fs.read_text` | `fs:read` | 仅 `.runtime`、`docs`、`research` 根下；返回文本 |

插件侧 API：

```python
from quant_system.harness.sandbox_api import host_call

now = host_call("clock.now")
```

## 4. 命令行

```bash
pquant plugin audit                                        # 列出插件信任层级/权限/未声明权限
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant plugin sandbox --path plugins/community_my_plugin \
    --permissions market:read --method compute_signal --payload '{"symbol":"BTCUSDT"}'
pquant plugin sandbox --path ... --method evaluate_risk --timeout 3
```

退出码：`0` 成功；`1` 执行/启动失败（含超时、崩溃）；`2` 参数错误；`3` 权限拒绝。

## 5. 资源与故障边界

- **超时**：父进程对 `startup` 与每次 `call` 计时，超时即 `kill()` worker 并抛
  `SandboxTimeout`；下次调用需显式重启。
- **内存**：POSIX 上支持 `SandboxLimits(memory_limit_mb=...)`（`RLIMIT_AS`）；
  **Windows 无等价原语**，目前只靠超时与崩溃隔离兜底（诚实披露）。
- **崩溃**：worker 异常退出 → 父进程收到 EOF 并抛 `SandboxError`（含退出码），
  主进程不受影响。
- **导入护栏**：worker 内禁止 `ctypes` / `cffi` / `multiprocessing`，并禁止导入
  除协议/SDK 白名单外的 `quant_system.*` 内核模块（防止绕过权限门禁）。

## 6. 明确的限制（不要过度宣称）

1. 审计钩子是**合作式**：Python 层能挡“顺手越权”，挡不住刻意对抗（解释器漏洞、C 扩展逃逸）。
2. 没有 CPU 配额与真实内存隔离（Windows）；worker 卡死由超时兜底。
3. 父进程不持久化 worker 进程池：每次 CLI 调用新建 worker；Dashboard 集成时按需复用。
4. 插件间无隔离（各自独立 worker，但共享同一用户与文件系统权限）。
5. 未实现签名校验/来源校验（信任边界仍是“用户自己安装的插件”）。

## 7. 测试

```bash
pytest tests/quant_system/test_plugin_sandbox.py -q
```

覆盖：权限声明校验、正常 health/signal 调用、host_call 放行/拒绝、fs 写/网络未授权
被拦、`ctypes` 导入被拦、超时杀 worker、崩溃上报、CLI 契约。全部 hermetic（不联网）。

> 若要验证 Research OS 的 EDFS OS 级隔离沙箱（AppContainer / POSIX 进程组），运行：
> `pytest tests/quant_system/test_edfs_security_regressions.py -q`（36 项安全回归）。
