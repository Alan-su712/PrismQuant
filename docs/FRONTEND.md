# 前端可维护性说明（Dashboard · Lumen OS 2.0 / `v0.41.0`）

> 适用目录：`quant_system/dashboard/`（另见 Windows 11 原生桌面端预览版 `desktop-win/PrismQuantDesktop/`）。本文件是开发者本地约定，不是宣传材料。
> 只读审计：`python scripts/frontend_audit.py`（CI 也会跑，体积/翻译键超出预算会失败）。
> 当前基线（`v0.41.0`，2026-12-22 实测）：9 个零构建纯 LF 外链 JS 共 **`1,510,146 B`**（已通过 `.gitattributes` 全平台锁定 LF，**0 WARN / 0 FAIL**；3,100 行后端翻译规则已按需懒加载至 `locales/en_backend_rules.json`），8 语种共 **`1,124`** 个 DOM 绑定 i18n 键（**0 未定义**）。

## 1. 文件职责与加载顺序

`index.html` 以固定顺序加载 9 个零构建 JS 文件（顺序有依赖，勿随意调整）：

| 顺序 | 文件 | 职责 | 实测体量（`frontend_audit.py`） |
|---|---|---|---|
| 1 | `i18n.js` | 8 语种字典 `I18N`（`1,124` 个 DOM 绑定键，0 未定义）、懒加载 `locales/en_backend_rules.json`、`t()`、`tFmt()`、`applyLanguageToDom()`、`setLanguage()` | `113,757 B`（`1,483` 行） |
| 2 | `kline_chart.js` | TradingView Lightweight Charts 液态玻璃 K 线主舞台、交互叠加与多周期切换 | `99,340 B`（`2,315` 行） |
| 3 | `research_os.js` | 研究 OS 6 步工作台（截面/足迹/因子/快速回测/体制/CTA）、自定义 22px 液态玻璃日期选择器、阻尼弹簧 LLM 调度抽屉与影跑晋升 | `306,141 B`（`5,670` 行） |
| 4 | `trading_terminal.js` | 独立交易终端下单面板（`GET /api/terminal/klines`）、1-Click 实盘快单、盘口与渠道切换 | `113,433 B`（`2,768` 行） |
| 5 | `risk_center.js` | 独立一级风控中心（3×2 全对称六层纵深防御总控、敞口矩阵、拦截流、`<= 30x` 杠杆红线与 `>= 5x` 固定杠杆确认弹窗） | `47,289 B`（`910` 行） |
| 6 | `app_core.js` | 全局状态、SSE 增量同步、API 封装、顶栏、通知、Android 16 M3 Expressive 物理动效 / Classic Aurora Glass 双 UI 风格与语言切换 | `166,024 B`（`3,226` 行） |
| 7 | `settings_extras.js` | 13 客户端 Agent Hub、自定义 `.py` 6 门禁 AST 沙箱插件工作台（含毛玻璃 `0%->100%` 审计弹窗与只读源码检查器）、开发者参数中心、延迟测速与设置搜索 | `109,388 B`（`2,265` 行） |
| 8 | `app_panels.js` | 其余核心业务面板渲染（设置抽屉主控、5 核心策略目录与 9 基线折叠抽屉、模拟盘/预测/多所衍生品/调度中心） | `461,162 B`（`8,335` 行） |
| 9 | `onboarding.js` | 60fps 3D 光学三棱镜零信任登录门户、可选本地管理员锁屏（同步保护 `/evidence` 认证，未登录返回 `401`）、防篡改恢复、5 步引导向导与科普手册 | `52,582 B`（`1,128` 行） |

> **关键端到端接口与鉴权约定**：
> - `GET /api/terminal/klines`：独立交易终端与 TradingView 液态玻璃 K 线主舞台的统一行情端点。
> - `GET /evidence`：0/35 科学证伪账本零 CDN 静态页；当启用可选本地管理员登录锁时，后端强制校验管理员会话 Cookie，未认证请求返回 HTTP `401`。

新增面板代码的落点：图表 → `kline_chart.js`；研究台 → `research_os.js`；交易终端 → `trading_terminal.js`；风控中心 → `risk_center.js`；开发者/自定义 `.py` 插件/Agent Hub/搜索扩展 → `settings_extras.js`；引导/管理员认证/CTA 向导 → `onboarding.js`；通用 UI/状态/M3 Expressive 动效 → `app_core.js`。新增任何 JS 模块须同步更新 `server.py`、`scripts/frontend_audit.py`、`tests/quant_system/test_frontend_audit.py` 与 `tests/quant_system/test_frontend_static_linker.py`。

## 2. 硬性约定（都有测试兜底）

1. **三语必须完整**：HTML 里每个 `data-i18n` / `data-i18n-placeholder` / `data-i18n-title` 键，
   必须在 `i18n.js` 的 `zh-CN` 与 `en` 字典里同时存在且非空；繁中由 `toZhTW()` 自动转换。
   `data-i18n-title` 由 `applyLanguageToDom()` 写回 `title` 属性。
2. **禁止 emoji 字符**：UI 文案里不要用 emoji 区字符（`\u2600-\u27BF`、`\U0001F300-\U0001FAFF`）；
   勾选标记用 `√`（U+221A），不要用 `✓`（U+2713）或 `✔`。
3. **内联事件处理器只能用全局函数**：`onclick="foo()"` 的 `foo` 必须已在某个外链 JS 中定义
   （`test_frontend_static_linker.py` 会静态解析校验）。
4. **JS 启动必须兼容测试沙箱**：不要使用 `window.setTimeout` / `window.fetch` 等只在真实浏览器挂载的成员；
   直接用全局 `setTimeout` / `fetch`。Node 测试沙箱没有这些 `window` 成员。
5. **体积预算**：单文件建议 `<= 520,000 B`（~520 KB）、硬上限 `650,000 B`（~650 KB）；dashboard JS 总量建议 `<= 1,550,000 B`（~1.55 MB）、硬上限 `1,750,000 B`（~1.75 MB）。
   预算由 `scripts/frontend_audit.py` 在 CI 检查（当前总量 **`1,510,146 B`** 处于绿区且远低于 `1,520,000 B` 目标线与 `1,750,000 B` 硬上限，`.gitattributes` 已全平台锁定 LF 换行）。
6. 提交前至少跑：`pytest tests/quant_system/test_frontend_static_linker.py tests/quant_system/test_dev_cli_and_tuning.py tests/quant_system/test_live_security_e2e.py tests/quant_system/test_ui_sovereignty_and_quant_v4.py -q`。

## 3. 为什么暂不拆分 `app_panels.js`

`app_panels.js` 经多轮模块外迁后已从历史峰值 595 KB 收敛至当前的 `8,335` 行 / `461,162 B`，但体量仍偏大。进一步安全拆分需要真正的 JS AST（esprima/acorn/esbuild）
来保证函数边界的正确性；本机曾尝试在离线/代理环境下安装 `esprima` 失败，手写词法扫描器在模板字符串、
正则字面量与中文注释上会切错代码块，直接搬移有引入运行时错误的风险（`test_live_security_e2e` 的 Node
启动测试会暴露大部分问题，但仍有静默回归的空间）。因此当前策略是：

- 先量化与守住预算（本文件 + 审计脚本 + CI 门禁）；
- 拆分时用 AST 工具按“面板/渲染器”整块迁移，并在原文件保留 `window.renderXxx = newRenderXxx` 兼容别名，
  `index.html` 的脚本顺序先不动；
- 每迁一块，跑一次前端相关测试与 `pquant up` 冒烟。

## 4. 审计脚本输出含义

```
python scripts/frontend_audit.py          # 人类可读
python scripts/frontend_audit.py --json   # CI/测试用
```

- `files`：每个 JS 的字节数、行数、顶层函数数量（拆分工作量的基线）；
- `load_order`：从 `index.html` 实际解析出的加载顺序；
- `i18n.missing_keys`：HTML 中出现了但 `zh-CN` 字典未定义的键（应为空）；
- `budget.ok`：体积预算是否通过，`warns` 给出接近上限的文件。

退出码：0 通过；1 超预算或缺翻译键；2 找不到 dashboard 目录。
