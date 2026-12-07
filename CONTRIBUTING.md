# Contributing to PrismQuant / 贡献指南

感谢你关注并参与 PrismQuant 的开发与研究！PrismQuant 是一个**本地优先、科研纪律严明、双域隔离**的开源量化终端，所有代码变更都必须守住 **零未来函数、8 语种零泄漏、风控默认 Fail-Closed** 三大底线。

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

### 全量含慢测试验证（数据层与封存校验）
```bash
pytest tests -m slow -q
```

### 必过门禁重点说明
1. **三语零泄漏门禁 (`tests/quant_system/test_dev_cli_and_tuning.py::test_full_trilingual_i18n_zero_leakage`)**:
   - 测试会解析 `quant_system/dashboard/index.html` 的静态 DOM 并通过 `node` 真机执行 JS 片段，严格核验：
     - 所有静态可读中文文本必须绑定 `data-i18n` / `data-i18n-placeholder`；
     - `I18N['zh-CN']` 与 `I18N.en` 键完全对齐，且 `I18N.en` **禁止残留任何汉字**；
     - 简繁转换与三语引导文案无遗漏。
   - **修改 `quant_system/dashboard/index.html` 或 `quant_system/cli_i18n.py` 后必须单独运行此测试确认通过**。
2. **数据层与防前视守卫测试**:
   - `tests/research/test_seal.py`、`tests/research/test_data_layer_v1.py`、`tests/research/test_data_layer_v2.py`、`tests/quant_system/test_anti_overfitting.py`。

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

## 4. 扩展指南 (How to Extend PrismQuant)

### A. 新增交易渠道 / 券商适配器
1. **加密货币多交易所接口（Alpha-X / Omni）**:
   - 实现 `quant_system/prism_core/exchanges/base.py` 中的 `OmniExchangeAdapter` 协议（含 `exchange_info`, `premium_index`, `orderbook_imbalance`, `klines`, `place_maker_protected_entry`, `flatten_position` 等）。
   - 在 `quant_system/prism_core/exchanges/registry.py` 注册 `ExchangeProfile` 与适配器工厂。
2. **通用券商/现货渠道**:
   - 对齐 `quant_system/venues/base.py` 接口规范，并在 `quant_system/venues/factory.py` 与 `quant_system/runtime_config.py`（`VENUE_PRESETS`）完成注册。
   - 若支持实时行情流，在 `quant_system/prism_core/realtime/ws_stream.py` 补充对应的 WebSocket 帧订阅与 `ingest_exchange_message()` 解析逻辑。

### B. 新增策略或实验数学模块
1. **标准策略**:
   - 在 `quant_system/strategy/` 新增策略模块，并注册到 `quant_system/strategy/registry.py`（`STRATEGY_REGISTRY`；未经过充分样本外与模拟盘验证的策略必须标记 `paper_only=True`）。
   - 若涉及历史审计回测，同步注册到 `AUDIT_REGISTRY`。
2. **实验数学流形 / 因子与内核算子**:
   - **TradFi 向量化 AST 算子**：在 `quant_system/tradfi_kernel/ast_engine.py`（`_OPERATOR_SPECS`）扩展纯函数式 `(T, N)` 张量算子，必须严格实现精确因果 `lookback_fn` 且通过 `PitGate` 零前视回归校验；组合分配与战略契约扩展见 `manifold_allocator.py` 与 `strategy_manifest.py`。
   - **Crypto 微结构与执行内核**：在 `quant_system/prism_core/pulse_kernel/`（`microstructure_book.py`、`queue_sim_engine.py`、`reflex_orchestrator.py`）保持事件驱动因果性与真实队列排位/逆向选择惩罚约束。
   - **V4.5/V5 实验流形**：在 `quant_system/experimental/` 实现严格因果（`as_of <= t`）的矩阵/序列算子，并在 `quant_system/experimental/quantum_lab_pipeline.py` 与 `__init__.py` 中完成接入与单元测试覆盖。

---

## 5. Pull Request 提交规范

- 分支命名：`feat/<topic>`、`fix/<topic>`、`docs/<topic>`、`research/h<N>-<slug>`。
- Commit 信息遵循 Conventional Commits（例如 `feat(venues): ...`、`fix(risk): ...`、`docs(release): ...`）。
- 提交前确认：
  - 未修改或提交任何 `.runtime/`、`data_clean/`、`holdout/`、`.dpapi`、`.env` 文件；
  - `pytest tests -q` 通过；
  - 所有对外暴露的安全风控默认值保持 **Fail-Closed**（不可默认放开实盘或高杠杆）。
