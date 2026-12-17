# PrismQuant v0.34.0 — 数据说明与 PIT 防泄漏边界

> [<- 返回首页](../README_ZH_CN.md) | [English](DATA_SPECIFICATION.md) · **简体中文**  
> 关联文档：[资产与模块盘点](ASSET_INVENTORY_ZH.md) · [快速开始指南](QUICK_START_ZH.md) · [历史数据层验收](research/DATA_LAYER_ACCEPTANCE.md) · [撮合真实性说明](EXECUTION_REALISM.md) · [声明与证据账本](CLAIMS_ZH.md)

本文档完整说明 **PrismQuant v0.34.0** 的本地数据仓表结构、L0–L3 数据富度分级与近似口径披露、Point-in-Time（PIT）防未来函数守卫、合成演示数据隔离红线、SQLite WAL 事件索引与本地零遥测隐私边界。

---

## 1. 本地三大数据域总览

PrismQuant 所有运行与研究数据均严格留在本地磁盘，划分为三个互不混淆的数据域：

| 数据域 | 默认本机路径 | 存储引擎 | 核心用途 |
| --- | --- | --- | --- |
| **Research OS 富微观数据仓** | `.runtime/quant_system/research_os/market_warehouse.duckdb` | DuckDB（跨进程 `.duckdb.lock` 文件锁 + `RLock` 保护） | 加密与美股多周期 OHLCV + 订单流 + 衍生品/宏观微结构数据仓 |
| **历史 PIT 学术审计数据层** | `data_clean/pre2025/`（本地私密）+ `holdout/`（封存目录） | Parquet + CSV + SEC `companyfacts`，由 `research/data_layer/guard.py` 守卫 | 严格封口于 `<= 2024-12-31` 的 H1–H35 预登记历史审计数据集 |
| **运行时日志与事件索引** | `.runtime/quant_system/logs/`（`YYYY-MM-DD.jsonl`、`.event_index.sqlite`、`archive/*.jsonl.gz`） | 追加式 JSONL + SQLite WAL | 交易/风控审计日志、毫秒级增量检索与超大历史日志安全压缩归档 |

---

## 2. DuckDB 富微观数据仓表结构

默认路径定义于 `quant_system/research_os/data_warehouse.py`（`DEFAULT_WAREHOUSE_PATH = RUNTIME / "research_os" / "market_warehouse.duckdb"`）。

内置默认标的池：

- **加密核心池（`CRYPTO_RICH_UNIVERSE`，12 标的）**：`BTCUSDT`, `ETHUSDT`, `SOLUSDT`, `BNBUSDT`, `XRPUSDT`, `DOGEUSDT`, `ADAUSDT`, `AVAXUSDT`, `LINKUSDT`, `SUIUSDT`, `LTCUSDT`, `ARBUSDT`
- **美股核心池（`TRADFI_RICH_UNIVERSE`，12 标的）**：`SPY`, `QQQ`, `NVDA`, `AAPL`, `MSFT`, `AMZN`, `META`, `TSLA`, `AMD`, `AVGO`, `GLD`, `TLT`（可扩展至 `TRADFI_BROAD_50_UNIVERSE`）

### 表 1：`rich_bars`

主键：`PRIMARY KEY (market, symbol, interval, ts)`

| 字段 | DuckDB 类型 | 默认值 | 字段语义（加密市场 vs 美股市场） |
| --- | --- | --- | --- |
| `market` | `VARCHAR NOT NULL` | — | 市场命名空间（`crypto` / `tradfi`） |
| `symbol` | `VARCHAR NOT NULL` | — | 大写标的代码（如 `BTCUSDT`、`SPY`） |
| `interval` | `VARCHAR NOT NULL` | — | K 线周期（`1m`、`5m`、`15m`、`30m`、`1h`、`4h`、`1d`；美股 `4h` 支持基于 Yahoo `60m` 重采样） |
| `ts` | `BIGINT NOT NULL` | — | K 线起始 UTC Unix 秒级时间戳 |
| `o` | `DOUBLE NOT NULL` | — | 开盘价（Open） |
| `h` | `DOUBLE NOT NULL` | — | 最高价（High） |
| `l` | `DOUBLE NOT NULL` | — | 最低价（Low） |
| `c` | `DOUBLE NOT NULL` | — | 收盘价（Close） |
| `v` | `DOUBLE NOT NULL` | — | 基础成交量（Base Volume） |
| `qv` | `DOUBLE` | `0.0` | 计价成交额（Quote / Dollar Volume；美股为 `v * c`） |
| `trades` | `BIGINT` | `0` | 加密：交易所真实成交笔数；美股：高频子柱活跃脉冲代理 |
| `tbv` | `DOUBLE` | `0.0` | 加密：交易所原生主动买入量（Taker Buy Base Vol）；美股：BVC 数学近似主动买量 |
| `tbqv` | `DOUBLE` | `0.0` | 加密：交易所原生主动买入额（Taker Buy Quote Vol）；美股：BVC 近似 `tbv * c` |
| `oi` | `DOUBLE` | `0.0` | 加密：合约持仓量（Open Interest）；美股：严格因果前向对齐的 `^VIX` 隐含波动率 |
| `oi_usd` | `DOUBLE` | `0.0` | 加密：持仓量名义美元价值；美股：`^VIX * qv / 100.0` 波动率加权成交代理 |
| `funding_rate` | `DOUBLE` | `0.0` | 加密：永续资金费率；美股：严格因果对齐的日化 10 年期美债利率 `(^TNX / 100) / 252` |
| `taker_ls_ratio` | `DOUBLE` | `1.0` | 主动买卖多空比（`tbv / max(sell_v, eps)`） |
| `source` | `VARCHAR` | `''` | 数据来源溯源标识（交易所源、BVC 聚合源或 `offline_deterministic_benchmark`） |

### 表 2：`warehouse_sync_log`

主键：`PRIMARY KEY (market, symbol, interval)`

| 字段 | DuckDB 类型 | 说明 |
| --- | --- | --- |
| `market` | `VARCHAR NOT NULL` | 市场命名空间（`crypto` / `tradfi`） |
| `symbol` | `VARCHAR NOT NULL` | 标的代码 |
| `interval` | `VARCHAR NOT NULL` | K 线周期 |
| `bar_count` | `BIGINT NOT NULL` | 当前 `(market, symbol, interval)` 切片的已入库总根数 |
| `min_ts` | `BIGINT NOT NULL` | 最早 K 线 UTC Unix 秒级时间戳 |
| `max_ts` | `BIGINT NOT NULL` | 最新 K 线 UTC Unix 秒级时间戳 |
| `richness_level` | `VARCHAR NOT NULL` | 数据富度评级（`L0_EMPTY` / `L1_NAKED_OHLCV` / `L2_REAL_ORDERFLOW` / `L3_FULL_MICROSTRUCTURE`） |
| `source` | `VARCHAR NOT NULL` | 入库时记录的真实来源标签 |
| `synced_utc` | `VARCHAR NOT NULL` | 最近一次同步的 ISO-8601 UTC 时间戳 |

### 表 3：`corporate_actions`（v0.34.0）

主键：`PRIMARY KEY (market, symbol, effective_ts)`

| 字段 | DuckDB 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `market` | `VARCHAR NOT NULL` | — | 市场命名空间（`tradfi` / `crypto`） |
| `symbol` | `VARCHAR NOT NULL` | — | 大写标的代码 |
| `effective_ts` | `BIGINT NOT NULL` | — | 生效 UTC Unix 秒级时间戳 |
| `action_type` | `VARCHAR NOT NULL` | — | 公司行动类型（如拆股 / 并股） |
| `split_ratio` | `DOUBLE` | `1.0` | 检测或登记的拆并股比例 |
| `prev_close` | `DOUBLE` | `0.0` | 生效前一根 K 线收盘价 |
| `open_price` | `DOUBLE` | `0.0` | 生效时开盘价 |
| `volume_ratio` | `DOUBLE` | `1.0` | 跨边界成交量比值 |
| `auto_detected` | `BOOLEAN` | `TRUE` | 是否为入库阶段自动检测 |
| `note` | `VARCHAR` | `''` | 审计备注 |
| `detected_utc` | `VARCHAR` | `''` | 检测时间（ISO-8601 UTC） |

### 平台官方优先与混源自动清理器（Mixed-Source Purger · v0.34.0）

- **美股市场**：日内与日线均优先拉取 4 大官方券商（`Schwab` / `IBKR` / `Alpaca` / `Tradier`）数据，Yahoo Finance 仅作兜底；当向同一 `(market, symbol, interval)` 切片写入官方券商数据时，混源清理器自动清除旧 `yahoo_*` 记录，防止复权口径混杂。
- **加密市场**：优先拉取主交易所官方接口（`Binance fapi` / `Bybit V5` / `OKX V5`），切换回官方主源时自动清除旧 `binance_vision_rich` 记录；`omni_scanner` 遇 Binance HTTP `451` 时自动通过 TLS 加固路径回退至 OKX。

---

## 3. L0–L3 数据富度分级与透明近似披露

`assess_data_richness()`（`quant_system/research_os/data_warehouse.py`）在因子评估、HMM 拟合与回测前对每个序列执行自动门禁评级：

| 富度分级 | 量化覆盖率判定条件 | 推荐最小样本深度 | 门禁与告警行为 |
| --- | --- | --- | --- |
| **`L0_EMPTY`** | `n == 0` | — | 空仓阻断，提示同步数据或初始化演示仓 |
| **`L1_NAKED_OHLCV`** | `tbv` 覆盖 `< 70%` 或 `trades` 覆盖 `< 70%` | `1,200`（美股 `15m`）/ `1,500`（`5m/15m/1h`）/ `500`（其他） | 标记 `is_naked_k = true`；发出裸 K 警告，严禁将裸 OHLCV 直接用于微结构订单流策略 |
| **`L2_REAL_ORDERFLOW`** | `tbv` 覆盖 `>= 70%` 且 `trades` 覆盖 `>= 70%`（缺 `oi` / `funding_rate`） | 同上 | 可用于订单流特征，但缺少衍生品/宏观上下文 |
| **`L3_FULL_MICROSTRUCTURE`** | 满足 `L2`，且 `oi` 覆盖 `>= 10%` 或 `funding_rate` 覆盖 `>= 10%` | 同上 | 解锁完整微结构订单流 + 衍生品/跨资产宏微观特征体系 |

### 跨市场真实口径透明披露

1. **加密市场（原生 L3 真实逐笔订单流 + 衍生品微结构）**：
   - 分页拉取交易所原生 12 字段 K 线，保留真实逐笔汇总的成交额（`qv`）、成交笔数（`trades`）、主动买入量（`tbv`）与主动买入额（`tbqv`）；
   - 按严格因果时间戳（`ts_deriv <= ts_bar`）前向对齐历史持仓量（`oi` / `oi_usd`）、资金费率（`funding_rate`）与主动买卖多空比（`taker_ls_ratio`），支持 Binance / Bybit / OKX 多所容灾切换。

2. **美股市场（5m / 15m — 透明标注的 BVC / CLV 数学近似主动买卖拆分）**：
   - 公开与零售级美股 K 线源不包含交易所逐笔主动买卖方向标签。PrismQuant **绝不将美股数学近似值伪装为真实逐笔成交**，并在源码（`orderflow_features.py`）与界面中明确标注「非真实逐笔成交」：
   - **数据仓子柱 BVC 聚合（`_bvc_classify_subbars`）**：对高频子柱（嘉信 `1m` 或 Yahoo `5m`）执行严格因果的 Lopez de Prado **Bulk Volume Classification（BVC）**（仅使用过去 20 根子柱滚动标准差与正态 CDF，将主动买概率截断于 `[0.06, 0.94]`），重采样到目标周期并严格因果前向对齐 `^VIX` 与 `^TNX`；
   - **特征层 CLV 回退（`orderflow_features.py`）**：若输入 K 线不含 `tbv`，采用 `0.6 * CLV + 0.4 * body_direction`（其中 `CLV = clip((c - l) / (h - l), 0.05, 0.95)`）近似拆分主动买量，明确打标 `mode = "bvc_ohlcv"`。

---

## 4. Point-in-Time（PIT）守卫、历史样本封口与防泄漏红线

### 4.1 动态股池无前视筛选、缩水夏普审计与组合研究内核（v0.34.0）

在 `quant_system/strategy/dynamic_universe.py`、`quant_system/research_os/overfit_metrics.py` 与 `quant_system/research_os/cta_engine.py` 中：

- 动态选池与截面排序严格基于截至 `t` 时刻的已收盘前缀序列执行，并内置持仓保留连续性规则（`resolve_active_dynamic_universe`），阻断幸存者偏差与前视泄漏；
- Bailey & López de Prado 缩水夏普比率（`compute_deflated_sharpe_ratio`）对观测夏普与试验离散度统一按 `sqrt(eff_ppy)` 执行频率归一化，结合 **Newey-West HAC** 自相关稳健标准误与邻域参数高原稳健度（`score_parameter_plateau`），统一惩戒多重试错偏差；
- `cta_engine.py` 内置 **GP-2013 精确闭式动态调仓**（`w_aim = 1 / (1 + phi * a)`）、**Man AHL (2015)** 钟形防过热趋势响应、**盯市漂移换手核算（mark-to-market drift turnover）** 与 **破产熔断停机（bankruptcy halt）**。

### 4.2 `<= 2024-12-31` 历史样本封口守卫与封存 `holdout/`

在 `quant_system/data/pit_guard.py` 中：

- 硬编码样本上界常量：`SAMPLE_END = date(2024, 12, 31)`；
- **统一日期归一化与防篡改缓存失效（v0.34.0）**：`_normalize_date()` 在封口比对前将 `datetime`、`pd.Timestamp`、`date` 及带 `.date()` 方法的对象统一归一化为 `datetime.date`；`_file_identity()` 以 `(mtime_ns, size, ino, 全文流式 SHA-256)` 构成单文件与递归 glob 缓存键，防止运行中途覆写文件或伪造 `mtime` 绕过历史封口校验；
- **Fail-Closed 越界异常（`OutOfRange`）**：凡 Parquet 文件（`ensure_parquet_max`、`ensure_glob_max`）、CSV 事件表（`ensure_csv_dates`）、价格数据集（`ensure_price_dataset`）或 SEC `companyfacts` 财报 JSON（`assert_payload_dates`，同时校验 `end` 与 `filed`）中出现晚于 `2024-12-31` 的日期，加载器**立即抛出 `OutOfRange` 中断执行**，严禁静默过滤截断后继续运行；
- **封存样本隔离**：`reject_holdout(path)` 默认拒绝任何位于 `holdout/` 目录下的路径，防止研究迭代误碰 2025+ 封存样本；
- **公开与私密历史数据边界**：原始历史 PIT 美股与期权数据仓（`data_clean/pre2025/`）因第三方数据再分发授权限制未纳入公开仓库；35 项预登记假设的完整证伪账本（`0/35` 通过）、7,977 条试验日志（`research/trials.csv`）及逐年字段可用率验收表（[`docs/research/DATA_LAYER_ACCEPTANCE.md`](research/DATA_LAYER_ACCEPTANCE.md)）均全面开源可核查。

### 4.3 硬锁 80% 样本内 / 20% 样本外盲测与严格因果 HMM

- **80% / 20% 时间硬切分**：`split_in_out_sample(bars, oos_ratio=0.20)`（`data_warehouse.py`）、`run_two_stage_simulation()`（`two_stage_sim.py`）与 `cta_engine.py` 硬性锁定前 80% 为样本内研发训练区，后 20% 为样本外盲测区（OOS）。
- **严格因果 4-State HMM**：`fit_hmm_regimes(..., train_end=oos_split, causal_only=True)`（`hmm_regime.py`）执行**市场日历对齐（market-calendar alignment）** 与 **仅基于样本内（IS-only）的体制锚点选择**，仅在 `<= train_end` 上执行 Baum-Welch 参数拟合，全序列体制推断采用严格前向滤波 `_forward_filter_causal`，仅基于当前及历史观测计算 $P(S_t \mid X_{1:t})$，彻底杜绝后向平滑或全序列 Viterbi 解码引入的未来函数泄漏。未来扰动不变性已由 `tests/quant_system/test_cta_backtest_hardening.py` 回归锁定。

---

## 5. 合成演示数据（`offline_deterministic_benchmark`）隔离红线

运行 `pquant data init --demo`（`quant_system/research_os/onboarding.py`）或离线确定性基准回退（`generate_correlated_universe_benchmark`）时，系统强制执行三条隔离红线：

1. **强制来源打标**：所有生成的合成 K 线统一标记 `source = "offline_deterministic_benchmark"`，绝不伪装为真实交易所行情；
2. **真实数据优先保护**：`init_demo_warehouse()` 按 `(market, symbol, interval)` 检查既有来源，**默认跳过已存在真实行情数据的切片**（除非用户显式传入 `--force`）；每次重跑演示初始化会先清理同切片旧合成行以保证确定性；
3. **自动阻断晋升与实盘**：
   - `research_os/service.py` 向上层 API 与前端透出 `is_synthetic_fallback: true`；
   - `quant_system/backtest/runner.py`、`quant_system/research_os/ai_central_dispatcher.py` 与 `evidence_ledger.py` 自动禁止合成数据集晋升为冠军配方或进入任何实盘提案队列；
   - 实盘经纪层同样独立校验实时行情溯源，直接拒绝离线、合成或回退报价。

---

## 6. 本地事件日志、SQLite WAL 增量索引与安全归档

实现于 `quant_system/engine/event_index.py`（100% Python 标准库，零外部数据库进程依赖）：

- **每日 JSONL 原格式 100% 兼容**：交易、风控拦截与审计事件继续追加写入 `.runtime/quant_system/logs/YYYY-MM-DD.jsonl`，不破坏既有哈希链结构；
- **SQLite WAL 字节偏移增量索引（`.event_index.sqlite`）**：
  - 启用 `PRAGMA journal_mode=WAL;`、`PRAGMA synchronous=NORMAL;` 与 `PRAGMA temp_store=MEMORY;`；
  - 通过 `sync_state(file_name, byte_offset, mtime_ns)` 记录各文件同步字节偏移，将新增日志增量写入 `events(id, file_name, line_offset, ts, event_type, symbol, message, raw_json)`（唯一约束 `UNIQUE(file_name, line_offset)`，索引 `idx_events_ts` 与 `idx_events_type_ts`）；
  - `sync_incremental(max_files=14)` 仅增量解析最近 14 天日志的新增尾部字节，确保风控中心在数万条日志下依然毫秒级响应；
- **历史超大 JSONL 安全压缩归档（`rotate_oversized_jsonl`）**：
  - 对体积达到或超过 `20 MiB`（`20 * 1024 * 1024` 字节）的历史 `YYYY-MM-DD.jsonl` 自动压缩归档至 `.runtime/quant_system/logs/archive/<YYYY-MM-DD>.jsonl.gz`（gzip level 6），确认写入完成后再移除原始未压缩大文件；
  - **当日活跃日志硬保护**：严格按美东时区（`ET`）识别当日文件名，**绝不触碰当日活跃 `.jsonl` 日志**。

---

## 7. 本地优先隐私与零遥测边界

- **全部运行数据留存本机**：所有 DuckDB 行情仓、模拟/实盘账本、PrismVault 密文、HMAC 审计链、事件索引与用户配置均仅落盘于本机 `.runtime/` 及本地用户配置目录，绝不上传至任何云端服务器；
- **零遥测、零埋点、零外部 CDN**：不包含任何使用统计上报、崩溃回传或后台静默同步；仅当用户显式发起行情同步、券商/交易所连线、SEC/新闻拉取、可选自配 LLM 网关或手动检查更新时才会产生对应出站请求；Web 看板全站资产本地托管并由严格 CSP 锁定 `connect-src`；
- **发布前防泄密扫描**：`.runtime/`、`data_clean/` 与 `holdout/` 均纳入 `.gitignore`，且 `pquant release-audit --json` 会在构建发版前自动扫描仓库与 `.whl` 产物，确保无专有数据、凭据或运行记录混入公开发行包。
