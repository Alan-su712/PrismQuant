# 内核模块契约（Kernel Module Contracts · v0.41.0）

> 目的：把“不要架构倒流 / 不要未知模块引用 / 入口不可 import”从口头约定变成 **CI 可执行的门禁**。
> 检查器：`scripts/check_module_contracts.py`；CI 步骤：`python scripts/check_module_contracts.py`。
> **v0.41.0 实测基线**：**234 个受控 Python 模块**（25 个子包 + 15 个顶层模块）、**793 条模块级依赖边**、**0 违规**。
> 只检查**模块级 import**：函数内 `import` 视为“可选依赖 / 懒加载”的合法写法（例如重量级 numba/可选 SDK、避免循环依赖的运行时桥接）。

## 分层与允许方向

| 层 | 包 | 允许依赖 |
|---|---|---|
| L1 底座 | `data`、`security`、`broker`、`crypto_derivs`、`venues` | 同层、标准库、第三方 |
| L2 能力层 | `net`、`ops`、`prism_core`、`research_os` | L1、同层 |
| L3 组合层 | `backtest` | L1–L2 |
| L4 交互层 | `harness`、`trading_terminal` | L1–L3、同层 |
| L5 代理层 | `agent_bridge` | L1–L4 |
| L6 终端层 | `dashboard`、`cli` | 全部（终端与 CLI 可以调用一切能力） |

- 方向：**只能由高层 import 低层**；反向（L1→L6 等）在 CI 中失败。
- 例外必须显式登记在 `ALLOWED_REVERSE_EDGES` 并写明理由；原则是改为函数内懒加载。
- 任何模块不得 import `quant_system.__main__`（进程入口不是 API）。
- 目标模块必须真实存在，拼写错误/已删除模块会立即失败。

## 为什么这样切

1. **可替换性**：`dashboard` 可以整体换成 Web/Vue，而 `research_os`/`backtest` 不感知。
2. **可测试性**：低层不依赖终端，才能无 HTTP 地跑内核测试（当前 1,379 项自动化测试 / 191 个测试文件中绝大部分如此）。
3. **安全边界**：`security`/`venues` 不 import 高层，避免 UI 代码把凭据/网络语义带进安全原语。
4. **发布解耦**：未来把 dashboard 拆成独立仓库时，CI 契约可直接迁移。

## 例外策略

- 需要可选依赖（numba、cupy、交易所 SDK）→ 必须函数内 lazy import，并在 docstring 写明回退行为。
- 需要避免循环依赖 → 优先把共享类型下沉到低层模块；实在不行用 `TYPE_CHECKING` + 字符串注解。
- 新增顶层包时：同步更新 `LAYER_ORDER` 与本文档表格；未登记的包会被视为“无层级”，只做存在性检查。

## 运行方式

```bash
python scripts/check_module_contracts.py          # 人类可读
python scripts/check_module_contracts.py --json   # CI/工具消费
```

退出码：0 = 通过；1 = 存在违规（CI 直接失败）。测试：`tests/quant_system/test_module_contracts.py`。
