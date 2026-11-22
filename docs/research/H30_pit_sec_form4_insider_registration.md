# H30 SEC Form 4 高管/内部人集群公开市场增持（PIT 标普500，真实另类数据）：事先登记

- 登记日期：2026-11-22
- 假设编号：H30（第 7 批 4 个新维度研究预算中的第 3 个）
- 对应代码：`quant_system/backtest/pit_sec_form4_insider_audit.py`
- 唯一结果文件：`docs/research/H30_report.md`、`.runtime/quant_system/backtest/h30_audit_result.json`

## 1. 为什么做这一条

1. 此前 H1–H27 全部局限于公开日线 OHLCV 与季度财务报表（10-Q/10-K），尚未测试真正正交于价量/季报的 **免费另类公开数据**。
2. 学术实证（Lakonishok & Lee 2001；Cohen, Malloy & Pomorski 2012）长期证明：公司内部人（尤其是 CEO/CFO/总裁或多高管集群）用自有真金白银在公开市场买入股票（SEC Form 4 `TRANS_CODE == 'P'`），携带强私人信息增量，与传统价量动量低相关。
3. 本假设直接接入 SEC EDGAR 官方 2009Q3–2024Q4 全量 Form 3/4/5 公开市场交易数据集，严格按 **公开披露日 `filing_date < as_of`** 映射至 100% 无幸存偏差 PIT 标普500，检验纯内部人交易信号的独立选股能力。

## 2. 样本、股池与严格边界

- 评估期：`2010-01-01` 至 `2024-12-31`（净值从 `2009-12-31` 收盘的 `1.0` 起算）。
- 数据源：
  - `data_clean/pre2025/sec_form4_open_market.parquet`（经 `guard.ensure_parquet_max(..., "filing_date", 2024-12-31)` 封死，绝不使用 `trans_date`，严格 `filing_date < as_of` 防当日泄露）；
  - `data_clean/pre2025/prices.parquet` + `membership_intervals.parquet` + `Store("v2")`（精确 CIK 映射，零幸存偏差）。
- **绝不打开 `holdout/`**。

## 3. 事先写死的规则与参数（运行前冻结，运行后不得修改）

- 合格股池：每月末 `t` 属于 PIT 标普500 成分股、过去 60 日成交额中位数 `>= $2,000万`、具备完整 252 日历史收盘价。
- 纯内部人零拟合评分（回看过去 90 个自然日 `t - 90d <= filing_date < t`）：
  1. 提取：`n_buyers`（独立公开市场买入人数）、`buy_dollar`（公开市场买入总额）、`sell_dollar`（公开市场卖出总额）、`has_csuite_buy`（CEO/CFO/President/COO 买入标记）；
  2. `buy_intensity = log1p(buy_dollar / 10_000) * (1.0 + 0.5 * (n_buyers >= 2) + 0.5 * has_csuite_buy)`；
  3. `net_buy_ratio = (buy_dollar - sell_dollar) / (buy_dollar + sell_dollar)`（无交易记 `0.0`）；
  4. 综合分 = `0.5 * rank(buy_intensity) + 0.5 * rank(net_buy_ratio)`（截面百分位秩 `[0, 1]`，不混入任何价量动量或财报特征，纯净测试另类数据独立 Alpha）。
- 持仓构建：选 `Top-20`（`keep_rank = 35`），按 `dvol^0.75` 加权且单股上限 `10%`，月末信号 `t+1` 收盘成交，每边 `5 bps`（敏感性 0/5/10/20 bps）。

## 4. 判定门槛（六条全部同时通过才算通过）

- (a) 年化（5 bps）≥ SPY 年化 + 2.0pp，且高于 PIT 标普500 等权年化；
- (b) 全期夏普 > SPY 夏普；
- (c) 2010–2019 与 2020–2024 两个子区间各自年化或夏普至少一项高于 SPY，且年化落后不超过 3.0pp；
- (d) `t+2` 执行后超额年化为正且 ≥ 主结果超额年化的 85%；
- (e) 同池同 `dvol^0.75` 封顶 10% 加权 500 次随机选股（种子 `20261223`）原始 `p < 0.05`（同时汇报 `p_bonf = min(1, p × 30)`）；
- (f) 每边 20 bps 下年化仍高于 SPY（20 bps）。

## 5. 纯观察项（不进入判定，不得替换主结果）

1. `仅买有真实Form4增持股(动态仓位)`（只持当期 `buy_dollar > 0` 的前 20 只，不足 20 只按实际数量等权，无买入则持 SHY）；
2. `回看180天窗口(半年Form4)`；
3. `等权(Top-20)`。

计划试验次数：4 次（主结果 1 + 观察项 3），台账计数预计 `7950 → 7954`。

## 6. 运行记录

运行结束后才填写。

- 运行日期：2026-11-22
- 代码位置：`quant_system/backtest/pit_sec_form4_insider_audit.py`，运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_sec_form4_insider_audit --record`，只运行了这一次，没有改过任何参数。
- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7950 → 7954。
- 结果文件：`docs/research/H30_report.md`、`.runtime/quant_system/backtest/h30_audit_result.json`
- 是否使用 holdout：否
- 判定：**拒绝**（0/6）。(a) 未通过：策略 8.13% / SPY 13.80% / PIT等权 12.60%；(b) 未通过：策略 0.465 / SPY 0.844；(c) 未通过：2010–2019: 策略 年化11.33%/夏普0.67 vs SPY 年化13.46%/夏普0.93；2020–2024: 策略 年化2.00%/夏普0.21 vs SPY 年化14.49%/夏普0.75；(d) 未通过：主结果超额 -5.67% / t+2超额 -5.30%；(e) 未通过：p=0.992（随机夏普均值 0.653，95分位 0.795）；(f) 未通过：策略 6.85% / SPY 13.79%

