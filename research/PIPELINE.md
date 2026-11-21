# V47 可复用管线

这些模块来自已经冻结的 V47 自由现金流收益率路径。以后的策略可以调用同一套记账和检查，不得把 `research/trials.csv` 里的旧结果拿来选版本。

采用路径在 `research/experiments/v47_fcf_yield_momentum/run_backtest.py` 的 `build_fcf_targets` 与 `simulate_fixed`。同文件的 `main()` 仍是修复前的循环，会写 `result.json`，不要把它当作采用路径。

## 点时基本面

- 代码：`share_observations`、`shares_asof`、`load_point_in_time_fcf_and_shares`。自由现金流的期间滚动在 v43 使用的 `fundamental_momentum_backtest`。
- 输入：信号日、点时 CIK、`F:\AI Quant\.runtime\companyfacts.zip`。
- 输出：每个信号日、每个 CIK 的自由现金流，以及申报股数。股数标签先取 `dei.EntityCommonStockSharesOutstanding`，没有合格行才用 `us-gaap.CommonStockSharesOutstanding`。只保留 10-K、10-Q、20-F、40-F，且 `filed < t`、`end <= t`、期末距 t 不超过 180 天。
- 自由现金流：滚动十二个月的经营现金流减去资本开支绝对值。两套期末相差不超过 60 天。
- 局限：股数缺失的月份直接不能进入收益率排名。映射若指向重组后的 CIK，重组前的申报不会被读到。只读到单一类别、或读到另一类股票股数时，市值会偏。加权平均股数标签不会被当作流通股数。

## 未复权价格的市值口径

- 代码：`load_split_suffix`、`suffix_product_after`。`build_fcf_targets` 在修复开关打开时使用。
- 输入：后复权收盘价、申报股数、申报期末、本地 `stock_splits`。
- 输出：市值 = 后复权收盘价 × 申报股数 × 申报期末之后的拆股乘积。收益仍用含分红调整的价格。
- 局限：`main()` 第 866 行仍是「收盘价 × 申报股数」，没有拆股后缀。`stock_splits` 里不只有整数拆股。申报日到 t 之间的拆股要乘，申报期末之前的拆股不能再乘。多类别公司和股数口径错误见 `reports/v47_closeout.md`，本文件不改正它们。
- 检查：`tests/test_v47_split_cap_continuity.py`。已知拆股前后一个交易日，市值变动应与当日价格变动同量级，不能跳出接近拆股倍数的台阶。

## 退市处理

- 代码：`simulate_fixed`。`DELIST_GAP_SESSIONS = 10`，`PRIMARY_DELIST_RETURN = -0.30`。
- 输入：持仓、真实报价掩码、每个代码的最后报价位置。
- 输出：连续缺报价达到第 11 个交易日，且之后不再有报价时，当天收益记为给定的退市收益率，不收手续费和滑点。识别只用在盈亏上，不放进选股。临时缺口沿用上一笔真实价格，下一笔真实价格再补全段收益。选中但买不到的位置留现金。
- 局限：一次运行只有一个退市收益率，没有按代码区分并购、破产和原因不明。没有成交对价文件时，并购也会走 −30%。这与「并购按最后可得价或收购对价」不一致。明细见收尾报告，账本没有因此改写。

## 成本分开记账

- 代码：`simulate_fixed` 的手续费参数和滑点参数。
- 输入：换手，以及每边的手续费、滑点，单位是基点。
- 输出：决策情形是每边手续费 5 bp、滑点 0。滑点 5、10、20 bp 只作敏感性。税不进账。
- 侵蚀的算法：手续费侵蚀 = 零成本年化减手续费 5 bp、滑点 0 的年化。滑点侵蚀 = 后者再减同一手续费加上该档滑点的年化。
- 局限：退市那天的折扣不收手续费和滑点。未成交的仓位不加这两项成本。

## 七项自查

脚本是 `research/experiments/v47_fcf_yield_momentum/audit_fixed.py`。七项与 `reports/audit_v47_fixed.md` 第三节相同，这里只列接口，不改那份报告。

| 项 | 输入 | 输出 | 局限 |
|---|---|---|---|
| SPY 含分红基准 | 本地与外部的 SPY 调整收盘价 | 同窗口年化、夏普、回撤 | 对不上时只记差异，不改策略 |
| 成本 | 同一条目标持仓，多组基点 | 年化差 | 不把更高的一档改成决策情形 |
| 分年度 | 净值 | 每年收益 | 单年不用于选版本 |
| 未来函数 | 信号日与成交日错开 | 收益变化 | 只报告，不因此改规则 |
| 随机打乱 | 日收益，固定种子 | 打乱分布和 p 值 | 一次检验的种子不能事后更换 |
| 参数 ±20% | 历史长度等已有参数的上下 20% | 年化变化 | 这是敏感性，不是新的搜索 |
| 数据质量 | 价格、成分、申报的覆盖 | 缺口和异常计数 | 发现系统性错误只记录，不在同一次运行里修复 |

## 随机打乱检验

- 代码：`audit_fixed.py` 里对采用净值日收益做的打乱。
- 输入：策略日收益、打乱次数、随机种子。
- 输出：打乱夏普的分布，以及真实夏普在该分布中的位置。
- 局限：打乱破坏了截面结构以外的路径。p 值只回答这一次预设检验，不能拿来重新挑选 V1–V47。

## Fama-French 回归

- 代码：`load_french`、`regress`。
- 输入：策略月收益、Kenneth French 五因子加动量。
- 输出：截距、因子载荷、t 统计、拟合优度。
- 局限：无风险利率在绩效定义里按 0 处理时，截距不是另一套夏普。t 统计低于事先写定的门槛时，按登记的句子解释，不改因子去追 t 值。

## Deflated Sharpe

- 代码：`walk_historical_sharpes`、`deflated_sharpe`。
- 输入：采用路径的日收益、历史上已有绩效单元格的夏普、试验次数、样本长度。
- 输出：Bailey and López de Prado 的紧缩夏普。
- 局限：诊断里的试验次数是当时数到的绩效单元格，不是 `research/trial_counter.txt`。两个数字回答的不是同一个问题。紧缩夏普不能用来把旧版本改成可采信。

## 区块自助法

- 代码：`block_bootstrap`。
- 输入：策略与 SPY 的日收益、区块长度、抽取次数、随机种子。
- 输出：夏普差的区间。
- 局限：区块长度是预设的。区间盖住 0 时，不能靠缩短区块或增加抽取来得到一个更窄的结论。

## 新实验怎么接

先填 `research/research_registry_template.md` 的副本并保存。登记之后不改。然后才运行。每跑完一个策略或一套参数，在 `research/trials.csv` 追加一行，并把 `research/trial_counter.txt` 的整数加 1。版本写成「说明」的行只解释口径，不是一次试验，不加这个整数。以后唯一的试验次数 N，就是 `trials.csv` 里版本不是「说明」的数据行数。`trial_counter.txt` 里的整数必须等于这个 N，不能另计。当前这个数是 7828。说明行不加这个整数，也不删除已有行。

Deflated Sharpe 的 7861 不是 N。它是 `walk_historical_sharpes` 在 `research/` 和 `reports/` 的 json 里数到的、夏普为有限数的绩效单元格。跳过 `.git`、`__pycache__`、`node_modules`、`.runtime`、`snapshot_v47_original`、`fixed_outputs`、`Data`、`.venv`，跳过大于 20MB 的文件，跳过 trail 含 `/benchmark`、`aligned_vs_` 或 `fold` 的单元格，列表只看前 200 个字典。和台账按路径对齐后，两边都有的是 7741。只在这 7861 里的 120 条，trail 含有 benchmark 这个词，但跳过条件是子串 `/benchmark`，所以 `development_benchmarks` 进了 7861、没有进台账。只在台账里的 87 条是：78 条 fold，4 条 `fixed_outputs` 汇总（+A、+A+B、+A+B+C、原始），以及 5 条来源只有文件路径、没有 trail 的结果（`deepseek_buffer_review_v27.json`、`quantdinger_factor_benchmark.json`、`hourly_spy_asymmetric_result.json`、`qlib_style_alpha_result.json`、`walkforward_direction_result.json`）。120 减 87 等于 33，这是口径差，不是 33 次漏记的运行。2025-01-01 及以后的数据在 `holdout/`，使用规则见该目录的 `README.md`。

## 数据层版本开关

- 代码：`research/data_layer/version.py`。环境变量 `AIQ_DATA_LAYER_VERSION`。
- 输入：空，或 `legacy`，或 `v1`，或 `v2`。
- 输出：默认 `legacy`。V47 的 `run_backtest.py` 不导入这个开关，仍走自己的加载器。
- 局限：不设变量时，新调用方看到的是旧口径。要多类别市值、点时 CIK 和 15 个月陈旧规则，必须显式选 `v1`。`v2` 在 `v1` 之上增加合理性状态码，不改变 `legacy` 和 `v1`。

## 多类别市值

- 代码：`research/data_layer/shares.py`、`evaluate.py`。规则 M1、M2、M3。
- 输入：两个股数标签 `dei.EntityCommonStockSharesOutstanding`、`us-gaap.CommonStockSharesOutstanding`；finsaber 在当天的未复权收盘价；点时价格里的未复权收盘价；本地拆股后缀。
- 输出：公司市值，或一个原因码。原因码按 `CIK_GAP`、`MULTICLASS_PRICE_MISSING`、`SHARES_MISSING`、`STALE`、`OK` 的顺序只留一个。只有 `OK` 才写出市值。
- 多类别：同一 CIK 下至少两个代码的 finsaber 收盘价相对差距大于 1bp（`CLASS_GAP = 1e-4`）。收盘价相同的改名副本，例如多数交易日的 FB/META、FI/FISV，不算第二类。
- M1：每一类都有股数、也都有未复权价格时，市值是各类股数乘各类价格的和。本地申报没有类别维度，这一条目前做不到。
- M2：判成多类别但点时价格少于两个，市值留空，原因码 `MULTICLASS_PRICE_MISSING`。
- M3：股数读不到，或有类别维度但没有维度到代码的本地映射，市值留空，原因码 `SHARES_MISSING`。不做前向填充，不用另一类的价格代替，不使用记得的换算比例。
- 局限：约有不到 1bp 的双类别交易日会被当成同一序列，从而用合计股数乘一个价格。改名副本里约有超出 1bp 的交易日会被当成多类别。BRK-A 不在本地行情里，BRK-B 在股数申报仍新鲜时会得到 `OK`，那个市值不是按类别加总的公司市值。`v1` 在两个标签之间让 15 个月内的新行压过陈旧行，避免一份很老的 DEI 挡住后来的 GAAP。这只在 `v1`。`legacy` 仍是先遇到哪个标签就用哪个。

## 市值合理性（只在 v2）

- 代码：`research/data_layer/plausibility.py`、`evaluate.py` 的 `_apply_v2`。`legacy` 和 `v1` 不发出这些状态。
- 被标成 `MCAP_IMPLAUSIBLE` 或 `SHARES_JUMP` 的月份视为缺失，市值留空，不得拿去选股。
- R1：该月是历史标普 500 成分，且算出来的公司市值小于 10 亿美元，状态 `MCAP_IMPLAUSIBLE`。等于 10 亿美元不标。
- R2：相邻两个申报期的股数比大于 3 或小于 1/3，且两个期末之间没有 `stock_splits` 记录，状态 `SHARES_JUMP`。现金股利列不拿来抵消。
- R3：同一代码相邻信号月，市值变动倍数和未复权价格变动倍数相差超过 2 倍（大的除以小的严格大于 2），状态 `SHARES_JUMP`。
- M2 补充：代码以 `-A` 或 `-B` 结尾时，另一类必须有点时价格。没有则 `MULTICLASS_PRICE_MISSING`，不用这一类的价格乘未分维度股数。BRK-A 不在 `prices.parquet` 里，所以 `v2` 的 BRK-B 走这一条。`v1` 仍把 2011-09-30 的 BRK-B 标成 `OK`。
- 输出：`research/data_layer/output_v2/`。不覆盖 `output/` 里的 v1 面板。
- 局限：`-A`/`-B` 以外的双类别，例如 GOOGL/GOOG，仍只靠价格差识别。没有类别维度时，两类都有价格也只能标未解决，不能做 M1。

## 点时 CIK

- 代码：`research/data_layer/evaluate.py` 的 `resolve_cik`。
- 输入：当天 finsaber 上该代码的唯一 CIK，以及申报的 `filed` 日期。`company_tickers.json` 是当前映射，不拿来回填历史。
- 输出：当天可用的 CIK，或 `CIK_GAP`。可用指该 CIK 在 t 之前已经有申报。若厂商 CIK 的首份申报不早于 t，先找同一代码在 t 之前用过、且当时已有申报的更早 CIK。
- Alphabet 与 Google：只有厂商 CIK 是 `0001652044`、继任实体名含 ALPHABET、前身 `0001288776` 的实体名含 GOOGLE、且双方的交接日都是 2015-10-29 时，才用前身。`filed < t`，所以 2015-10-29 当天的新申报还不能用。这个交接日还有另外两家公司的末份申报，代码没有因此给它们做交接。
- 局限：finsaber 把 Alphabet 的 CIK 回填到了 GOOG 和 GOOGL 的全部历史。点时规则用申报日把它挡在首份申报之前，不把未来的 CIK 写回过去。同一代码换 CIK 的本地记录只有 AGN、ESRX、GGP、MYL 四组；ESRX、GGP、MYL 不在成分面板里。

## 股数覆盖率

- 代码：`research/data_layer/build_panel.py`、`status.py`。
- 输入：2010-01-29 至 2024-11-29 的 179 个信号月，历史成分，`v1` 的自由现金流和股数状态。
- 输出：`research/data_layer/output/coverage_rows.csv`、`coverage_summary.json`。每个成分月一个状态。有自由现金流的月份按年、再按市值三档汇总。三档只用当年 `OK` 的市值，没有市值的月份是「未分档」。
- 门槛：有自由现金流的月份里，某年 `OK` 占比低于 95%，该年不合格。句子是「数据层不合格：后续使用市值类因子的策略暂不得使用该年份数据，需先解决」。不改 95% 这个数。
- 局限：`CIK_GAP` 多数没有自由现金流，所以不进 95% 的分母；全成分计数要另外看。未分档里才有失败，大中小三档因为只含 `OK` 而显示为全部通过。这不是这三档真的没有缺股数。上面这几句描述的是 `output/` 里的 v1 面板。v2 的分年占比、携带市值分档和缺失名单在 `research/data_layer/output_v2/coverage_summary.json`，不覆盖 v1 输出。

## 2024-12-31 之前的派生申报

- 代码：派生包在 `data_clean/pre2025/companyfacts.zip`，旁边有 `READY` 和 `companyfacts_bounds.csv`。规则是删掉 `end` 或 `filed` 晚于 2024-12-31 的观测，其余原序保留。
- 输入：`.runtime/companyfacts.zip`。
- 输出：`v1` 在 `READY` 存在时只读派生包。V47 的硬编码路径仍是 `.runtime/companyfacts.zip`。
- 局限：派生包重放的是当前封存行情上的净值，与直接读 `.runtime/companyfacts.zip` 逐日相等，容差是 0。它与 `fixed_outputs/adopted_nav.csv` 不是逐日一致。只读副本在 `holdout/companyfacts_original.zip`，SHA256 与 `.runtime/companyfacts.zip` 相同。源文件仍在 `.runtime`，没有删掉。V47 的硬编码路径仍指向 `.runtime/companyfacts.zip`。派生包不能当作 `v47-fixed-final` 的替代输入。嘉信行情的 2024-12-31 之前提取在 `data_clean/pre2025/schwab` 和 `schwab_all_stocks`，原始缓存仍留在 `research/data`，没有移进 `holdout/`。
