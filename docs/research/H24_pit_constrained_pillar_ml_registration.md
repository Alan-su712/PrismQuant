# H24 受经济符号约束的非负收缩五柱元机器学习（PIT 标普500）：事先登记

- 登记日期：2026-11-22
- 假设编号：H24（第 6 批 6 个研究预算中的第 3 个）
- 对应代码：`quant_system/strategy/pit_constrained_pillar_ml.py`、`quant_system/backtest/pit_constrained_pillar_ml_audit.py`
- 唯一结果文件：`docs/research/H24_report.md`、`.runtime/quant_system/backtest/h24_audit_result.json`

## 1. 为什么做这一条

1. 此前 H12–H15、H17–H18、H21 证明：在 20–31 个原始高噪特征上做无约束 ML，模型会反复翻转经济符号并过拟合短期噪声，导致样本外 Rank IC 接近 0 甚至为负。
2. H22 进一步表明：若将“估值（FCF/EBIT）”与“股息/回购”固定占 50% 权重，在 2019–2024 成长周期会严重拖累收益。
3. 本假设检验 **极低自由度 + 严格经济符号非负约束的五柱元学习（4 个自由度）**：将 31 特征固定聚合为 5 个经济符号向上的正交因子柱（`quality_cma`、`valuation`、`payout`、`momentum`、`growth_sue`），每半年在严格清洗（`label_end_idx <= refit_t`）的历史 3 个月前向排名收益上，求解带单纯形约束（`beta >= 0, sum(beta) = 1`）与先验 L2 正则的凸二次规划，再向等权先验收缩 50%（`w = 0.5 * 0.2 + 0.5 * beta_hat`）。该设计在数学上保证任何因子柱都不会翻负，同时允许模型在样本外动态顺应主导风格（成长/动量 vs 价值/红利）。

## 2. 样本、股池与严格边界

- 评估期：`2010-01-01` 至 `2024-12-31`（净值从 `2009-12-31` 收盘的 `1.0` 起算）；训练历史从 `2002-01-01` 起扩展。
- 股池：PIT 标普500（`data_clean/pre2025/prices.parquet` + `membership_intervals.parquet` + `Store("v2")`，全部经 `guard` 封死在 `2024-12-31`；**绝不打开 `holdout/`**）。
- 严格前向清洗：每半年重训日 `refit_t`（6 月末与 12 月末），仅使用满足 `label_end_idx <= refit_t` 的历史 3 个月前向截面排名收益 `y_rank` 作为训练标签，零标签泄露。

## 3. 事先写死的模型与组合规则（运行前冻结，运行后不得修改）

- 5 柱输入：`compute_5_pillar_matrix(X_31)`，输出 5 列均已居中在 `[-0.5, +0.5]`。
- 样本衰减：36 个月半衰期指数权重 `w_m = 0.5 ** (age_months / 36.0)`，各月内样本总权归一。
- 凸优化目标（`scipy.optimize.minimize`, `SLSQP`）：
  - 最小化 `mean_w((P @ beta - y_rank)^2) + 0.05 * ||beta - 0.2||^2`，约束 `beta_k >= 0` 且 `sum(beta) = 1`。
  - 先验收缩：`weights = 0.5 * 0.2 + 0.5 * beta_hat`（每柱权重恒在 `[0.10, 0.60]`）。
  - 若某次重训前可用清洗样本少于 12 个月，直接回退为等权 `[0.2, 0.2, 0.2, 0.2, 0.2]`。
- 持仓构建：月末按 `score = P @ weights` 排序，选 `Top-20`（`keep_rank = 35`），按 `dvol^0.75` 加权且单股上限 `10%`，`t+1` 收盘成交，每边 `5 bps`（敏感性 0/5/10/20 bps）。
- 同步诚实汇报样本外 3 个月与 1 个月平均 Spearman Rank IC，以及逐年学到的五柱权重轨迹。

## 4. 判定门槛（六条全部同时通过才算通过）

- (a) 年化（5 bps）≥ SPY 年化 + 2.0pp，且高于 PIT 标普500 等权年化；
- (b) 全期夏普 > SPY 夏普；
- (c) 2010–2019 与 2020–2024 两个子区间各自年化或夏普至少一项高于 SPY，且年化落后不超过 3.0pp；
- (d) `t+2` 执行后超额年化为正且 ≥ 主结果超额年化的 85%；
- (e) 同池同 `dvol^0.75` 封顶 10% 加权 500 次随机选股（种子 `20261213`）原始 `p < 0.05`（同时汇报 `p_bonf = min(1, p × 24)`）；
- (f) 每边 20 bps 下年化仍高于 SPY（20 bps）。

## 5. 纯观察项（不进入判定，不得替换主结果）

1. `纯等权5柱(无ML倾斜)`（检验 ML 倾斜相对纯 5 柱等权的增量）；
2. `Top-12(cap=15%)`（`keep_rank=20`）；
3. `无50%先验收缩(全用最优beta)`（`weights = beta_hat`，检验收缩的作用）。

计划试验次数：4 次（主结果 1 + 观察项 3），台账计数预计 `7926 → 7930`。

## 6. 运行记录

运行结束后才填写。

- 运行日期：2026-11-22
- 代码位置：`quant_system/backtest/pit_constrained_pillar_ml_audit.py` 与 `quant_system/strategy/pit_constrained_pillar_ml.py`，运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_constrained_pillar_ml_audit --record`，只运行了这一次，没有改过任何参数。
- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7926 → 7930。
- 结果文件：`docs/research/H24_report.md`、`.runtime/quant_system/backtest/h24_audit_result.json`
- 是否使用 holdout：否
- 判定：**拒绝**（0/6）。(a) 未通过：策略 10.74% / SPY 13.80% / PIT等权 12.60%；(b) 未通过：策略 0.638 / SPY 0.844；(c) 未通过：2010–2019: 策略 年化10.67%/夏普0.71 vs SPY 年化13.46%/夏普0.93；2020–2024: 策略 年化10.86%/夏普0.56 vs SPY 年化14.49%/夏普0.75；(d) 未通过：主结果超额 -3.06% / t+2超额 -3.25%；(e) 未通过：p=0.567（随机夏普均值 0.653，95分位 0.791）；(f) 未通过：策略 9.94% / SPY 13.79%

