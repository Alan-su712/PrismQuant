# Contributing to PrismQuant / 贡献指南

感谢你关注并参与 PrismQuant 的开发与研究！PrismQuant 是一个**本地优先、科研纪律严明、双制品同源**的开源量化终端，所有代码变更都必须守住 **零未来函数、8 语种零泄漏、风控默认 Fail-Closed** 三大底线。

---

## 0. 产品聚焦宪章：「二留、二冻、三砍」与双制品分发

为避免项目沦为战线过长、质量失控的“全市场缝合怪”，PrismQuant 执行严格的范围聚焦纪律：

### 「二留、二冻、三砍」反缝合怪宪章 (Product Focus Charter)
- **二留（唯一深耕核心）**：
  1. **预测市场 × Deribit 期权曲面定价猎手**（`quant_system/prediction/`）：基于 Polymarket CLOB L2 真实可执行盘口与 Deribit 隐含分布 / 去偏首达障碍定价，配合 V2 独立结算账本；
  2. **AlphaForge (CADS) 跨模态因子进化与平行影子竞技场**（`quant_system/research_os/`）：因果面板横截面张量 AST、逐截面正交残差门、四维数学死因解剖修复、多折 Purged WF + CPCV PBO 反退化裁判。
- **二冻（稳定冻结态，0 新特性扩张）**：
  1. **美股 / 加密左轨 90 天冻结模拟盘**（`allweather_hrp_dual_mom` × `meta_carry_4h`）：仅做稳定性维护，严禁修改冻结策略逻辑；
  2. **Web 看板（`:8770`）与 CLI（`pquant`）**：仅保持核心引擎 API 同步与缺陷修复，不再堆砌新前端花活。
- **三砍（永久停止扩张，不接受此类功能 PR）**：
  1. **不再扩充第 13 家券商或交易所适配器**；
  2. **不再向手动交易台添加散户炒股软件式的画线、社区、资讯流或伪高级订单 UI**；
  3. **严禁将观察态支线（离线无 LLM 事件、5m/15m 极短周期、观察态多腿套利/做市）放开自动动用资金**。

### 「同源一核，双制品分发」跨平台架构
- **Windows 主力一体机**（`desktop-win/`）：`.NET 10 + Avalonia 11 + Skia` 原生工作站 + 内嵌独立 Python 3.12 引擎（`engine\`），数据落用户可写 `%LocalAppData%\PrismQuant\runtime`，零前置开箱即跑；
- **macOS / Linux / VPS 轻量极客包**：PyPI `pip install prismquant-os`（完整量化内核 + CLI + `:8770` 本地 Web 工作台）。

> 涉及实盘执行、风控硬门、金库加密、`holdout/` 守卫、预测账本及发布签名的路径已通过 `.github/CODEOWNERS` 强制绑定 `@Alan-su712` 审阅。

---

## 1. 开发环境搭建 (Development Setup)

### 环境依赖
- **Python**: `>= 3.11`（推荐 `3.12`）
- **Node.js**: `>= 18`（推荐 `20 LTS`，用于运行看板三语 `index.html` AST 与运行时零泄漏门禁测试）
- **Git**

### 本地初始化

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install --upgrade pip
pip install -e . pytest
```

验证命令行入口是否就绪：

```bash
pquant --help
```

---

## 2. 自动化测试与质量门禁 (Testing & Quality Gates)

### 常规快速回归测试
默认配置（`pyproject.toml` 中 `addopts = "-m 'not slow'"`）会跳过耗时较长的全量历史扫描测试：

```bash
pytest tests -q
```

### 历史数据与封存校验
`-m slow` 只选择带慢测试标记的用例。当前公开测试集没有这类用例，零项收集不能作为全量历史扫描通过的证据。下面的守卫测试使用隔离样本，不读取封存数据。

```bash
pytest -q tests/quant_system/test_historical_date_guard.py tests/quant_system/test_anti_overfitting.py
pytest -q tests/quant_system/test_edfs_triggers_and_breakers.py::test_holdout_air_gap_blocks_2025_data_and_rolling_tail
pytest -q tests/quant_system/test_edfs_security_regressions.py::test_p0_3_air_gap_blocks_2025_panel_before_evaluator_and_future_rolling_ref tests/quant_system/test_edfs_security_regressions.py::test_p1_8_pit_guard_cache_invalidates_on_csv_parquet_and_glob_changes
```

### 必过门禁重点说明
1. **三语零泄漏门禁 (`tests/quant_system/test_dev_cli_and_tuning.py::test_full_trilingual_i18n_zero_leakage`)**:
   - 测试会解析 `quant_system/dashboard/index.html` 的静态 DOM 并通过 `node` 真机执行 JS 片段，严格核验：
     - 所有静态可读中文文本必须绑定 `data-i18n` / `data-i18n-placeholder`；
     - `I18N['zh-CN']` 与 `I18N.en` 键完全对齐，且 `I18N.en` **禁止残留任何汉字**；
     - 简繁转换与三语引导文案无遗漏。
   - **修改 `quant_system/dashboard/index.html` 或 `quant_system/cli_i18n.py` 后必须单独运行此测试确认通过**。
2. **数据层与防前视守卫测试**按上面的命令执行。研究结论还需提交事先冻结的对照方案、分时段结果和多重检验记录。
3. **桌面端隐私回归**在微软视窗系统使用 `dotnet run --project tests/desktop/PrivacyCheck.csproj -c Release`，确认旧动画不能覆盖隐私遮罩、不同市场的账户缓存相互隔离。

---

## 3. 量化研究铁律 (Research Discipline: H1–H35 & Holdout Protection)

1. **严禁触碰 `holdout/`（红线中的红线）**:
   - `holdout/` 存放 2025 年及以后的封存样本外数据。
   - **任何代码、回测脚本、数据加载器或 PR 若读取、引用或间接探测 `holdout/`，将被无条件拒绝。**
   - 所有研究回测仅允许使用 `research/data_layer` 默认加载器（如 `data_clean/pre2025/` 严格截止至 `2024-12-31`）。
2. **先登记、后运行（Pre-Registration Protocol）**:
   - 仓库已在 `docs/research/`、`research/archive_audits/` 与 `research/pit_factors/` 归档 H1–H35 完整冻结实验。
   - 新增研究假设必须先在 `docs/research/` 编写 `H<N>_<slug>_registration.md` 登记文件（参考 `docs/strategy_registration.md` 模板），明确股票池、样本区间、固定规则、交易成本与判定门禁，冻结代码后**单次运行**并如实撰写 `H<N>_report.md`（含原始 $p$ 值与 Bonferroni / 多重检验校正 $p_{\text{bonf}}$）。
   - 严禁事后调参（p-hacking）或隐瞒失败假设。

---

## 4. 欢迎社区参与的三大方向 (Welcome Contributions)

本仓库已冻结新增券商/交易所适配器与散户看盘花活。为保证每一份 PR 都精准投入高价值核心，我们优先欢迎以下三类贡献：

### A. 桌面端跨平台适配与原生体验打磨
- 利用 `desktop-win/` 的 **Avalonia 11 + Skia** 跨平台底座，通过 `#if WINDOWS` 条件编译解耦少量 Win32 专属毛玻璃/托盘调用，逐步为 macOS / Linux 原生桌面端铺路；
- 优化 Skia 图表渲染性能、高 DPI 适配与无障碍体验（需通过 `tests/quant_system/test_desktop_win_native.py`）。

### B. 纯只读科研算子与证伪回归测试
- 在 `quant_system/research_os/` 补充严格因果的横截面/跨模态算子、前缀不变性对抗测试、四维死因解剖与反过拟合校验（依托 `purged_validation.py`、`overfit_metrics.py` 中的 DSR / PBO 门禁）；
- 所有新增算子必须保持零前视因果性，并通过 `scripts/check_module_contracts.py` 与 `tests/quant_system/test_alphaforge_scientific_rigor.py`。

### C. 多语种本地化与文档完善
- 校对 8 语种词条（`quant_system/dashboard/locales/`、`desktop-win/PrismQuantDesktop/Services/LocaleDictionary.cs`）以及新手指南、科研预登记模板与用户手册；
- 必须通过 `tests/quant_system/test_dev_cli_and_tuning.py::test_full_trilingual_i18n_zero_leakage` 与 `tests/quant_system/test_locale_pack_parity.py`。

---

## 5. Pull Request 提交规范

- 分支命名：`feat/<topic>`、`fix/<topic>`、`docs/<topic>`、`research/h<N>-<slug>`。
- Commit 信息遵循 Conventional Commits（例如 `feat(venues): ...`、`fix(risk): ...`、`docs(release): ...`）。
- 提交前确认：
  - 未修改或提交任何 `.runtime/`、`data_clean/`、`holdout/`、`.dpapi`、`.env` 文件；
  - `pytest tests -q` 通过；
  - 所有对外暴露的安全风控默认值保持 **Fail-Closed**（不可默认放开实盘或高杠杆）。
