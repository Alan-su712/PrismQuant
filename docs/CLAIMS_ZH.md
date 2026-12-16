# 宣称与证据对照表（Claims & Evidence Ledger）

> [English](CLAIMS.md) · **简体中文**
>
> 基线版本：PrismQuant `v0.32.0`（`Lumen OS 1.5`，PyPI 包名 `prismquant-os`，2026-12-16）—— **216** 个受控模块 / **727** 条依赖边 / **1,028** 项自动化测试（**149** 个测试文件）/ **42** 个顶层 CLI 命令。
> 目的：把 README / 看板 / 文档里所有“听起来很厉害”的数字与结论，逐条对应到可复现的证据（代码路径、测试、命令、产物），并写明边界。**凡不能验证的宣称，应删除或降级。**
>
> 使用：在仓库根目录、激活 venv 后执行；数字均为**单机单次测量**，随硬件/数据/网络/负载变化，不作普适保证。  
> **H1–H35 全量脱敏策略源码归档**：主仓内置 5 大典型死法 3 秒离线复现（[`examples/falsification_cases/`](../examples/falsification_cases/README.md)），全部 35 套脱敏策略审计源码、PIT 因子与配置已独立公开于 [**`Alan-su712/PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive)（不含私有原始行情数据）。

## 0. 回归门

```bash
ruff check . --select E9,F63,F7,F82,F
python scripts/check_module_contracts.py --json   # 216 受控模块 / 727 依赖边
python scripts/frontend_audit.py                  # 前端体积/i18n 契约（9 JS 1,714,905 B / 1,124 DOM 键）
pquant release-audit                              # 发布前脱敏检查
pytest tests -q                                   # 1,028 项自动化测试（149 个测试文件）
```

## 1. 性能宣称

| 宣称 | 证据 | 边界 |
| --- | --- | --- |
| CTA 快速回测（12 symbols × 3000 bars）约 1.4s；`--fast` 约 1.0s | `pquant backtest --mode cta --market crypto --interval 15m --limit 3000 [--fast]`；`tests/quant_system/test_backtest_speedups.py`；CHANGELOG 记录实测 | 需本地 DuckDB 富数据仓；首次 numba 编译约 0.2–0.4s 不计入；不同 CPU 差异明显 |
| 回测结果缓存命中约 1ms（冷启动约 1.0–1.5s） | `quant_system/backtest/cta_cache.py`；env `PRISMQUANT_BACKTEST_CACHE=0` 可禁用；key 含 9 个源文件指纹 + warehouse 指纹 | 源码或数据仓变化会失效；程序化 API 默认 `use_cache=False`，CLI 默认开启 |
| 微观结构特征 33 字段 / 3000 根约 15ms（向量化后，较逐窗口实现快约 18×） | `quant_system/research_os/orderflow_features.py`；新旧实现 33 字段 max abs diff = 0.0 | 依赖 NumPy 版本；等价性由测试锁定 |
| HMM 4 状态 Baum-Welch 3000 根约 40ms（numba）/ 纯 NumPy 回退约 0.5–1s | `quant_system/research_os/hmm_regime.py` `_get_numba_kernels()`；`tests/quant_system/test_hmm_accel.py` | numba 为可选依赖 `pip install -e ".[accel-cpu]"`；无 numba 自动回退，状态逐位一致、gamma ≤1e-7 |
| CSV/parquet 富数据仓 DuckDB 读取：12 标的 × 3000 根约 0.55–0.62s | `resolve_universe_panel` 批量读取路径；`load_rich_bars_many` | 磁盘缓存/首次查询影响；数据仓越大越慢 |
| 扩展性（合成行情、fast 模式）：24 标的×400 根约 0.5s；120 标的×1200 根约 16s；200 标的×1500 根约 40s；Python 峰值分配约 114MB | `python scripts/scalability_bench.py --symbols 200 --bars 1500 --json`；`tests/quant_system/test_scalability_smoke.py` | 合成行情、本机 CPU；耗时随标的数近似线性（每标的一次特征+HMM 计算）；不含数据读取/磁盘 IO；真实数据仓需另加 IO 时间 |

## 2. 正确性与前视防护

| 宣称 | 证据 | 边界 |
| --- | --- | --- |
| OOS 20% 盲测 + 最短 20 天样本量闸门；样本不足时明确“禁止实盘” | `cta_engine.py` OOS gate；`tests/quant_system/test_cta_backtest_hardening.py` | 门槛是启发式（20 天、DSR≥0.55、Sharpe≥0.5、回撤≤18%），不是统计定理 |
| 因果 HMM（只用 `train_end` 之前数据拟合，前向滤波） | `hmm_regime.py` `_forward_filter_causal`；`test_cta_backtest_hardening.py` 未来数据扰动测试 | “因果”指不使用未来信息，不代表模型正确 |
| Walk-Forward 只在 OOS 区域有效；样本不足回退并显式标注 | `cta_engine.py` walk_forward；`sample_region`/`note_cn` | 回退模式不是严格样本外 |
| 队列感知成交：浮点容差触价、击穿按主动流量封顶、零流量保守持有 | `quant_system/prism_core/alpha_x/queue_sim.py`；`tests/quant_system/test_queue_realism.py`；[`docs/EXECUTION_REALISM.md`](EXECUTION_REALISM.md) | 不建模逐档深度/撤单竞争/延迟/最小手数；OHLCV 流量为区间近似；CTA 回测**尚未接入**该队列模型 |
| 审计链可检测尾部截断/清空/删文件/v1 降级 | `tests/quant_system/test_audit_credibility_fixes.py::test_audit_chain_detects_*`；`.watermark.json` HMAC | 防篡改不等于防本机管理员删除整个目录；备份需用户自管 |
| 合成数据不晋级冠军、不出实盘提案 | `research_os/ai_central_dispatcher.py`；`tests/quant_system/test_release_hardening_round5.py` | 仅覆盖 Research OS 赛马/提案链路；其他模块若用合成数据需各自标注 |
| EDFS 事件驱动证伪调度器（追加式 `edfs_trials.csv`）、进程级永久 Air-Gap 与 Windows AppContainer / POSIX 隔离沙箱 | `quant_system/research_os/edfs/*`；`tests/quant_system/test_edfs_security_regressions.py`、`test_edfs_funnel_and_scheduler.py`、`test_edfs_triggers_and_breakers.py`、`test_edfs_ledger_and_policy.py` | 本机进程/AppContainer 隔离可阻断误读留出集、子线程越界与 DuckDB 外部访问，不防御内核 0-day 或同 OS 管理员主动篡改 |
| 自定义 `.py` 6 门禁 AST 沙箱插件（默认 `paper_only` 准入） | `quant_system/strategy/custom_plugins.py`；`settings_extras.js`（毛玻璃 `0%->100%` 审计弹窗与只读源码检查器） | 静态 AST 拦截危险导入/IO 与 `.shift(-k)`/`.bfill()` 前视偏差，但不代表策略具有统计显著盈利能力 |
| 美股 5×23 全时段风控护栏（盘前/盘后/夜盘、20:00–21:00 ET 清算窗硬拦截、强制限价、35/50 bps 独立点差上限、0.75×/0.50× 开仓折减、竞价缓冲）与每日日志隔离 | `quant_system/calendar.py`、`risk/gate.py`、`broker/paper_broker.py`、`broker/live_broker.py`、`engine/journal.py`；`tests/quant_system/test_us_23h_session.py`、`tests/quant_system/test_notifications_and_journal.py` | 底层 `Settings.us_session_mode` 默认 `"regular"`，操作台 `UserRuntimeConfig.us_session_mode` 默认 `"23h"`（可切 `regular`/`extended`/`23h`）；实际扩展时段成交仍受券商夜盘标的白名单与盘口流动性约束 |

## 3. 安全宣称

| 宣称 | 证据 | 边界 |
| --- | --- | --- |
| 零信任金库：`scrypt(N=16384, r=8, p=1)` + `AES-256-GCM`（外层 Windows DPAPI / POSIX `PBKDF2-HMAC-SHA256`）+ TOTP + 防爆破 + 未初始化时 fail-closed | `quant_system/security/*`、`SECURITY.md`；TOTP RFC 6238 官方向量、AES-GCM AAD 绑定、Host/Origin/CSRF 403 测试 | **本地威胁模型**：不防同一 OS 用户；`persist_permanent` 同用户信任边界；插件默认需 `PRISMQUANT_TRUST_USER_PLUGINS=1`；更新器不自动验签，需手动 `pquant verify-release` |
| Ed25519 发布签名（RFC 8032）+ 产物 SHA-256 + 钉死公钥 | `quant_system/security/release_manifest.py`、`docs/RELEASE_SIGNING.md`、`tests/quant_system/test_release_manifest.py` | 私钥离线保存；轮换需发版；签名验证失败时按 fail-closed 拒绝 |
| CSP：`connect-src` 仅自托管 + 行情 wss 白名单；无 CDN、无 npm 构建；启用本地管理员锁时 `/evidence` 受鉴权保护（未认证 `401`） | `quant_system/dashboard/server.py`；`docs/FRONTEND.md`；`python scripts/frontend_audit.py` | 浏览器纵深防御与可选本地会话锁（`hashlib.scrypt` + `HttpOnly; SameSite=Strict`），本机默认免登录直至手动开启 |
| 双域伴生/热切换/WS 生命周期有测试覆盖 | `tests/quant_system/test_multi_venue_parallel_continuity.py`、`test_live_security_e2e.py` | 测试为协议/状态机级，不等于跨平台长时间运行保证 |

## 4. 实盘与交易所能力

- **默认 paper 与杠杆硬天花板**：实盘需多重门禁：KILL_SWITCH、PrismVault、单笔硬上限、手输标的校验、确认短语、行情源可信检查（offline/fallback/proxy 源直接拒单）。加密永续全局杠杆硬封顶 `<= 30x`（已移除 `40x` 档位；固定杠杆 `>= 5x` 强制触发高风险确认弹窗）。策略目录提供 5 大核心策略 + 自定义 `.py` 6 门禁沙箱插件（`prismflow_ast_rmt` 已退役，9 项学术/未验证基线收于折叠抽屉）。
- **已实现但默认关闭**：Binance 私有 userDataStream（只读快照）、周期 REST 对账（只告警，严重漂移熔断）。
- **未完成/主动禁用**：其他交易所私有 WS 未接入；Gate.io / KuCoin 实盘建仓主动禁用（未实现交易所侧止损，避免裸仓）；Bitget 实盘解锁因无法远程核验提币权限默认阻断；Hyperliquid 只读；Alpaca / Tradier 仅客户端层；cloud-executor 仅为部署模板（daemon 未发布）。
- **不在保护范围**：交易所宕机/限频/不可抗力、用户误配密钥、私钥泄露。

## 5. 研究宣称

- **35 个假设、0 通过、pass_rate 0.0**：`docs/research/falsification_ledger.json`；评估窗口 2010-01-01 至 2024-12-31、5bps/边、t+1 收盘成交；holdout 2025+ 未打开。
- **解读边界**：0/35 是“在预设门槛下未被证伪”的记录，不等于“市场没有 alpha”，也不代表本系统不能盈利；它证明的是**证伪流程在工作**，不是收益承诺。
- 基准（SPY / PIT SP500 EW / QQQ）与门禁指标（Sharpe、MDD、DSR 等）均在 ledger 中，可复算。

## 6. 数字与措辞纪律

- 不承诺收益；所有性能数字注明“本机测量、条件相关”。
- 禁用“零拷贝 / 无锁 / 100% / 绝对 / 彻底终结”等未经代码或测试支撑的修饰；确需使用必须先在本表登记证据与边界。
- 修改任何宣称必须同步更新本表，并跑通第 0 节回归门。

## 7. 复现清单

```bash
pquant backtest --mode cta --market crypto --interval 15m --limit 3000 --fast
pquant data status --json
pquant verify-release --manifest dist/RELEASE_MANIFEST.json --signature dist/RELEASE_MANIFEST.sig --artifacts-dir dist
pquant release-audit
python scripts/frontend_audit.py
pytest tests -q
```

## 8. 进程与服务管理（M1）

| 宣称 | 证据 | 边界 |
|---|---|---|
| `pquant up` 是“本机 init”：按角色拉起看板/模拟盘，异常退出指数退避重启，退出时统一回收子进程 | `quant_system/ops/init_supervisor.py`；`tests/quant_system/test_init_supervisor.py`（7 例，hermetic） | 单机进程监督，非容器/权限隔离；健康探测连续失败只告警不重启 |
| 服务状态可跨终端查询与停止，日志按角色分流 | `.runtime/quant_system/services.json`、`services/<role>.pid`、`logs/<role>.log`；`pquant service status/stop/logs` | 状态文件由 `pquant up` 进程写入；`service stop` 对 Windows 控制台子进程使用 `taskkill /F`（强制终止，状态已先落盘） |
| attach 已存活角色、Windows 判活基于进程退出码而非仅句柄 | `InitSupervisor.start(attach=True)`、`pid_alive()` 用 `GetExitCodeProcess == STILL_ACTIVE` | 无法判定的 pid 视为不存活并清理，避免错误 attach |

## 9. 插件沙箱（M2）

| 宣称 | 证据 | 边界 |
|---|---|---|
| 外部插件在独立子进程中加载执行，崩溃/超时不会拖垮主进程 | `quant_system/harness/plugin_sandbox.py`、`quant_system/harness/sandbox_worker.py`；`tests/quant_system/test_plugin_sandbox.py`（14 例，hermetic） | 进程隔离，非内核/容器隔离；worker 每次 CLI 调用新建 |
| 运行时授权必须 ⊆ 插件 `plugin.json` 声明，未知权限直接拒绝 | `validate_permissions()`、`KNOWN_PLUGIN_PERMISSIONS`；测试 `test_manifest_declared_permissions_and_validation` | 声明上限来自 JSON，不接受插件代码自报权限 |
| 未授权能力（fs 写、网络、子进程、secrets）会被拦截 | worker `sys.addaudithook` 门禁 + 父进程 `host_call` 复核；测试覆盖 fs.write/network/`ctypes` | 合作式审计钩子，无法防御刻意对抗/解释器逃逸 |
| 超时与内存上限有明确语义 | `SandboxLimits`（invoke/startup/shutdown/`memory_limit_mb`）；超时即 kill；POSIX `RLIMIT_AS` | **Windows 无内存硬限**，仅超时+崩溃隔离兜底 |
| `pquant plugin sandbox` 可离线验证插件能力 | CLI 退出码 0/1/2/3；`pquant plugin sandbox --path plugins/example_volatility_guard --method health` | 未实现插件签名/来源校验 |

```bash
pquant plugin audit --json
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pytest tests/quant_system/test_plugin_sandbox.py -q
```

## 10. M3 上线门禁与纸交易 soak

| 宣称 | 证据 | 边界 |
|---|---|---|
| `pquant soak collect` 每天写一条可审计证据 | `quant_system/ops/soak.py`；`tests/quant_system/test_go_live_and_soak.py` | 只是证据收集器：不补齐缺失日期、不推断数字；同日重复收集会覆盖 |
| `pquant go-live check` 在证据不足时拒绝放行 | `quant_system/ops/go_live.py`；测试中 `blocking_failures` 断言 | 单机本地门禁，不是监管意义上的合规审查；不替代人工复核 |
| 门禁覆盖密钥/风控/对账/演练/soak | 同文件 `_credential_check`/`_risk_caps_check`/`_reconcile_check`/`_kill_switch_check`/`_soak_check` | 密钥仅检查“存在”，不检查交易所侧权限（提币权限需人工在交易所后台确认） |
| go-live 证据可复核 | `.runtime/quant_system/go_live_evidence/*.json`（配置 SHA256 + 逐项结果） | 本地文件，需自行归档；默认不随仓库提交 |
