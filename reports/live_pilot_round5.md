# 试点第五轮

日期：2026-11-10。确认栏：只读连接确认：否。

未改系统设置，没有改计划任务和注册表。未连接真实账户。未读取 `%LOCALAPPDATA%\AIQuant\schwab-oauth.dpapi` 的内容。占位仓位不是策略。

## 1. 令牌供给层

新文件 `research/live_pilot/token_provider.py`。试点期间只有这一处允许读、改、写令牌文件。真实 dpapi 路径在打开之前就被拒绝。测试只用临时目录里的假存储和假刷新函数。

读-改-写全程持跨进程文件锁。锁超时记为 `lock_timeout`，不重试，也不写令牌文件。access token 未过期就直接用。过期才刷新。刷新函数 `oauth_refresh` 只向 `https://api.schwabapi.com/v1/oauth/token` 发 POST。测试没有调用它。`ReadOnlyGateway` 没有 import 这个函数，仍然只有 GET。

失败分成 `auth`（refresh 过期或授权被撤销）、`network`、`lock_timeout`、`other`。最终失败写一条脱敏 JSONL，退出码不是 0，并提示：

需要由本人运行 python console\connect_schwab.py 重新授权

同一次运行里刷新最多再试 1 次。锁超时不重试。授权失败之后，下一次成功取令牌写一条带时间的成功记录。再下一次成功不再重复写。这两条才是 v2(c) 的依据。日志测试确认不含假令牌和完整账号。

两个进程同时刷新时，假计数只有 1，后一个进程看到的是先写回的未过期令牌，没有互相覆盖。

## 2. 预检

`research/live_pilot/preflight.py` 在对账入口之前运行。`AIQuant-V47-Forward` 或 `AIQuant-Console` 为 Ready 或 Running，或者有进程命令行含 `serve_console.py`、`v47_forward_paper.py`，就拒绝，并写明本工具不停用。假状态测试覆盖了通过和拒绝。

本机这两项任务现在仍是 Ready。所以直接跑对账入口会先被预检拒绝。本次没有停用它们。

## 3. 暴露面补查

没有连接数据库，没有读取密码字段。

QuantDinger 的模板是 PostgreSQL。`docker-compose.yml` 里的 `DATABASE_URL` 主机名是 compose 服务 `postgres`，端口 5432，库名 `quantdinger`。对外端口默认绑在 `127.0.0.1:5432`。这份目录没有实际的 `.env`，所以不能说那份配置已经指到本机正在跑的库。

本机正在跑的是服务 `postgresql-x64-17`，状态 Running，启动类型 Automatic。数据目录是 `C:\Program Files\PostgreSQL\17\data`。`postgresql.conf` 里 `listen_addresses = '*'`，`port = 5432`。监听清单里它在 `0.0.0.0:5432`。`pg_hba.conf` 的有效规则只有：

| 类型 | 地址 | 方法 |
|---|---|---|
| local | 本机套接字 | scram-sha-256 |
| host | 127.0.0.1/32 | scram-sha-256 |
| host | ::1/128 | scram-sha-256 |
| local / host replication | 同样只限本机 | scram-sha-256 |

套接字对所有网卡开放，局域网能碰到这个端口。认证规则不放行局域网地址，那些连接会被 PostgreSQL 拒绝。没有为它改配置。

研究代码里引用 `Lean/Data` 的位置：

| 文件 | 行 |
|---|---:|
| `research/hourly_spy_asymmetric.py` | 23 |
| `research/qlib_style_alpha.py` | 31 |
| `research/walkforward_direction.py` | 32 |
| `research/us_largecap_model.py` | 22 |
| `research/full_schwab_stock_backtest.py` | 194 |
| `research/schwab_market_data.py` | 109、180、205 |
| `research/experiments/v33_factor_ablation/us_largecap_model.py` | 23 |
| `research/experiments/v32_top50/us_largecap_model.py` | 23 |

默认数据加载器是 `research/data_layer/`。`paths.py`、`prices.py`、`store.py`、`build_panel.py`、`guard.py` 都不含 `Lean`。默认目录是 `data_clean/pre2025`。新测试锁定了这一点。上面那些旧脚本不是默认加载器。

DailyPaper 的算法名是 `AdaptiveLibraryBacktest`，类在 `Lean/Algorithm.CSharp/UsEquityLibrary/UsEquityLibraryAlgorithm.cs:219`，策略对象是 `AdaptiveLibraryStrategy`。命令行在 `console/daily_paper.py:78`，环境是 `live-paper-local`。回放起止和步长来自 `Lean/Launcher/config.json` 里该环境的 `paper-replay-start`、`paper-replay-end`、`paper-replay-pace-ms`。`research/trials.csv` 里没有这个算法或 DailyPaper 的登记。台账登记：未知。

## 4. 令牌政策

新文件 `PILOT_TOKEN_POLICY.md`。开头写明它不替换 `RUNBOOK_V2.md`。每周对账仍由你手动运行，不设新的计划任务。重新授权仍由你本人执行 `python console\connect_schwab.py`。

## 5. 测试

命令在 `F:\AI Quant`：

```text
python -m unittest discover -s tests -v
```

Python 3.12。72 项，103.988 秒，OK。v1、v2、v2.1、v2.2 和 `ReadOnlyGateway` 的原有测试没有改，仍然通过。
