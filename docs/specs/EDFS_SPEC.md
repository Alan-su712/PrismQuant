# PrismQuant EDFS (Event-Driven Falsification Scheduler) 开发规格说明书（融合增强版 v1.5）

## 0. 执行纪律与环境约束

1. **运行环境**：Windows PowerShell，环境变量使用 `$env:KEY="VALUE"`，禁止依赖 Bash 专属语法。
2. **复用优先**：所有 EDFS 模块落位于 `quant_system/research_os/edfs/`，直接复用 `quant_system/research_os/` 既有的 `overfit_metrics.py`、`factor_lab.py`、`two_stage_sim.py`、`evidence_ledger.py`、`asymmetric_scheduler.py` 及 `quant_system/strategy/custom_loader.py`，严禁另起炉灶造两套冲突系统。
3. **精简原则**：职责单一、单文件 ≤ 350 行、总核心代码量 800–1,500 行，禁止无意义抽象工厂。
4. **测试驱动与离线隔离**：全部单元测试必须支持离线零 API Key 运行（L2/L3 的 LLM 调用与回测引擎通过 `Protocol` 注入 Mock），严禁 `pytest` 发起外部网络或 LLM 请求。
5. **分阶段交付**：按 Phase 1 → Phase 4 顺序推进，每阶段完成后运行对应 `pytest`、`ruff` 与 `check_module_contracts.py` 全绿并汇报确认后再进入下一阶段。

---

## 1. 核心目标与架构定位（外脑 EDFS × 内核动态不公平 2.0）

- **外层 EDFS（事件驱动漏斗证伪状态机）**：
  - 彻底取代 24 小时无脑定时空转轮询；无新事件输入时强制保持 `SLEEPING`（0 试验、0 Token）。
  - 把“不公平”算力反向用于**分层处决假货**：L0/L1 零 LLM Token 秒杀 85–90% 垃圾，L2 占 15% Token 查参数稳健性与逻辑自洽，L3 占 85% Token 对 Top 5% 幸存者执行重型红队酷刑（2× 滑点、跨市场盲测、累计 DSR）。
  - 全部 L0–L3 试验强制写入 Append-Only 账本 `research/edfs_trials.csv`（不破坏原有中文表头 `research/trials.csv`），L3 实时读取历史累计有效试验分母 $\sum w_i$。
  - 四道硬熔断 + 双轨留出集气隙锁 + 熔断/冷却状态持久化到 `runtime/research_os/edfs_state.json`。
- **内层 `asymmetric_scheduler.py`（动态不公平因子内核 2.0）**：
  - 仅在 EDFS 被合法事件唤醒进入 L1/L2 时干活，提供 HMM 体制分槽防误杀保底、多标的联合体检与弱信号 0% 收缩保护，并受 EDFS 每日上限与变异深度熔断约束。

---

## 2. 真实仓库目录落位

```text
PrismQuant/
├── docs/specs/EDFS_SPEC.md                         # 本开发规格书
├── configs/scheduler_policy.yaml                   # EDFS 策略、配额与四道熔断配置
├── research/
│   ├── trials.csv                                  # 原有 0/35 中文表头归档账本（只读保留，零破坏）
│   └── edfs_trials.csv                             # EDFS Append-Only 无偏试验账本
├── quant_system/
│   ├── __main__.py                                 # 轻量 CLI 入口：pquant scheduler status / tick
│   └── research_os/
│       └── edfs/
│           ├── __init__.py
│           ├── models.py                           # 状态枚举、事件、任务、试验记录、异常与语义指纹
│           ├── policy.py                           # YAML 强校验配置加载器
│           ├── ledger.py                           # Append-Only 账本、有效 N 权重与防换皮家族追认
│           ├── triggers.py                         # 优先级事件队列、去重与持久化冷却防抖
│           ├── breakers.py                         # 四道硬熔断 + 双轨气隙锁（绝对封存日 + 尾部滚动窗）
│           ├── funnel.py                           # L0–L3 四级漏斗早停执行器
│           ├── adapters.py                         # Phase 4 薄适配层（接现有 AST / 快速回测 / DSR / Dispatcher）
│           └── scheduler.py                        # 状态机主控 + 运行态持久化 (edfs_state.json)
└── tests/quant_system/
    ├── test_edfs_ledger_and_policy.py              # Phase 1 验收
    ├── test_edfs_triggers_and_breakers.py          # Phase 2 验收
    └── test_edfs_funnel_and_scheduler.py           # Phase 3 & 4 验收
```

---

## 3. 六项 PrismQuant 融合增强修正

1. **无损账本隔离**：新建 `research/edfs_trials.csv`，绝不篡改现有中文表头 `research/trials.csv`，保证 `pquant evidence` 与 0/35 证伪证据链完好无损。
2. **双轨气隙锁（Dual-Mode Air-Gap）**：
   - `archive` 轨：严格校验 `data_end_date < holdout_seal_after_date`（默认 `2025-01-01`），违者抛 `HoldoutAirGapError`；
   - `rolling` 轨（适配 2026+ Crypto/美股实时增量数据）：物理剥离尾部 `rolling_holdout_days`（默认 30 天）或末尾 `20%`，拒绝任何触及封存尾窗的回测请求。
3. **防“换皮洗白变异深度”机制**：基于规范化 AST/代码语义指纹 `code_fingerprint` 在账本中追踪同质谱系；若新提交 `mutation_depth=0` 但与已失败/冻结家族语义指纹一致，强制归并谱系并追认变异深度与 `1.5×` 自适应惩罚。
4. **熔断与冷却持久化**：将 `state`（含 `TRIPPED`）、`cooldowns`、`consecutive_errors`、`frozen_families` 原子持久化至 `runtime/research_os/edfs_state.json`，防止进程重启绕过熔断继续烧 Token。
5. **内外双层协同**：`ai_central_dispatcher.py` 接入 EDFS 状态机，无新事件真休眠；有事件触发时复用 `asymmetric_scheduler.py` 体制保底与多标的体检能力。
6. **WebUI + CLI 透明可观测**：Phase 4 同时提供 `pquant scheduler status / tick --dry-run` 与研究台顶部精简 EDFS 状态仪表条。

---

## 4. 强制验收门槛（19 项 pytest 用例）

- **Phase 1 (`test_edfs_ledger_and_policy.py`)**：配置拒绝空转轮询、气隙不可开放、Append-Only 无删改接口、`KILLED_L0=0.0`、`KILLED_L1=1.0`、变异惩罚 `1.5×`、语义指纹防换皮家族追认、原 `trials.csv` 零破坏。
- **Phase 2 (`test_edfs_triggers_and_breakers.py`)**：无事件保持 `SLEEPING`、同类事件冷却防抖、`PAPER_DRIFT` P0 抢占暂停探索、绝对日期气隙拦截 `2025-01-01+`、滚动尾窗气隙拦截、每日 50 次 L1+ 熔断、变异深度 `>2` 冻结家族、连续 3 次报错熔断、重启后 `TRIPPED` 与冷却期持久化不丢失。
- **Phase 3 & 4 (`test_edfs_funnel_and_scheduler.py`)**：L0/L1 早停零 LLM 调用、L3 实时读取历史累计有效 N、异常分支 `finally` 强制记账、人工 `reset_breaker` 恢复、真实适配器与 `pquant evidence` / `pquant scheduler status` 联调全绿。
