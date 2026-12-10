# 前端可维护性说明（Dashboard）

> 适用目录：`quant_system/dashboard/`。本文件是开发者本地约定，不是宣传材料。
> 只读审计：`python scripts/frontend_audit.py`（CI 也会跑，体积/翻译键超出预算会失败）。

## 1. 文件职责与加载顺序

`index.html` 以固定顺序加载 9 个 JS 文件（顺序有依赖，勿随意调整）：

| 顺序 | 文件 | 职责 | 大致体量 |
|---|---|---|---|
| 1 | `i18n.js` | 8 语种字典 `I18N`（1,044 键）、`t()`、`tFmt()`、`applyLanguageToDom()`、`setLanguage()` | ~335 KB |
| 2 | `kline_chart.js` | 原生 Canvas K 线图渲染与交互 | ~61 KB |
| 3 | `research_os.js` | 研究 OS 6 步工作台（截面/足迹/因子/自定义日期快速回测/体制/CTA）与影跑晋升 | ~224 KB |
| 4 | `trading_terminal.js` | 独立交易终端下单面板、1-Click 实盘快单、盘口与渠道切换 | ~97 KB |
| 5 | `risk_center.js` | 独立一级风控中心（3×2 全对称六层纵深防御总控、敞口矩阵、拦截流与快捷调校） | ~47 KB |
| 6 | `app_core.js` | 全局状态、SSE 增量同步、API 封装、顶栏、通知、双 UI 风格与语言切换 | ~163 KB |
| 7 | `settings_extras.js` | Agent Hub、自定义 `.py` 策略插件管理、开发者参数中心、延迟测速、GitHub 更新与设置搜索 | ~68 KB |
| 8 | `app_panels.js` | 其余核心业务面板渲染（设置抽屉主控、模拟盘/预测/多所衍生品/调度中心） | ~392 KB |
| 9 | `onboarding.js` | 60fps 3D 光学三棱镜零信任登录门户、防篡改恢复、5 步引导向导、CTA 策略引导与科普手册 | ~44 KB |

新增面板代码的落点：图表 → `kline_chart.js`；研究台 → `research_os.js`；交易终端 → `trading_terminal.js`；风控中心 → `risk_center.js`；开发者/更新/搜索扩展 → `settings_extras.js`；引导/管理员认证/CTA 向导 → `onboarding.js`；通用 UI/状态 → `app_core.js`。新增任何 JS 模块须同步更新 `server.py`、`scripts/frontend_audit.py`、`tests/quant_system/test_frontend_audit.py` 与 `tests/quant_system/test_frontend_static_linker.py`。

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
5. **体积预算**：单文件建议 ≤ 600 KB、硬上限 700 KB；dashboard JS 总量建议 ≤ 1.45 MB、硬上限 1.6 MB。
   预算由 `scripts/frontend_audit.py` 在 CI 检查。
6. 提交前至少跑：`pytest tests/quant_system/test_frontend_static_linker.py tests/quant_system/test_dev_cli_and_tuning.py tests/quant_system/test_live_security_e2e.py tests/quant_system/test_ui_sovereignty_and_quant_v4.py -q`。

## 3. 为什么暂不拆分 `app_panels.js`

`app_panels.js` 约 10,650 行 / 595 KB，确实偏大，但安全拆分需要真正的 JS AST（esprima/acorn/esbuild）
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
