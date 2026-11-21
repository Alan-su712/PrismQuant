# 试点收尾

日期：2026-11-10。

未发送订单。未连接真实网络上的嘉信接口。未读取令牌内容。未执行 `pilot_prep.ps1`、`pilot_restore.ps1`、`serve_console.py`、`daily_paper.py`、`v47_forward_paper.py`。没有改计划任务、系统设置或注册表。占位仓位不是策略。

用法写在 `PILOT_FINAL.md`。研究状态写在 `RESEARCH_STATUS.md`。

## 交付物

| 路径 | 作用 |
|---|---|
| `research/live_pilot/pilot_cli.py` | 唯一入口：`list_account`、`reconcile`、`empty_check`、`status` |
| `research/live_pilot/readonly_http.py` | 只发 GET。默认主机 `api.schwabapi.com` |
| `research/live_pilot/token_provider.py` | 唯一应读写令牌的模块。兼容 `schwab_oauth` 的存储结构 |
| `research/live_pilot/weeks.py` | 连续一致周。漏周归零。连通检查不计入 |
| `research/live_pilot/preflight.py` | 任务或进程仍在就拒绝，自己不停用 |
| `research/schwab_oauth.py` | 读写函数增加可选路径。不传路径时仍是原来的本机文件 |
| `pilot_prep.ps1` | 只生成。停用两项任务并列出状态和进程 |
| `pilot_restore.ps1` | 只生成。恢复那两项 |
| `expected_state.template.json` | 空模板，没有真实值 |
| `PILOT_TOKEN_POLICY.md` | 谁可以写令牌 |
| `PILOT_FINAL.md` | 你本人按顺序做的步骤 |
| `RESEARCH_STATUS.md` | 没有通过的策略。新假设预算 2 个 |
| `tests/test_pilot_closed_loop.py` | 本机回环假服务器 |
| `tests/test_pilot_ast.py` | 只读文件没有下单调用 |

`RUNBOOK.md`、`RUNBOOK_V2.md`、V1 到 V2.2 的原文和它们的测试没有改。`ReadOnlyGateway` 的既有测试没有改。

## 怎么用

交互式终端里逐字输入确认短语。`list_account` 用 `CONNECT-READONLY-LIST`。其他会访问接口的子命令用 `CONNECT-READONLY-` 加上 `AIQ_PILOT_ACCOUNT_HASH` 的末 4 位。没有 TTY 就拒绝，没有绕过参数。哈希只在 `list_account` 的终端输出里出现，不进日志和报告。

对账顺序是预检、读预期文件、确认短语、经 `token_provider` 取令牌、GET 持仓、GET 订单、比较、写脱敏 JSONL、终端汇总。1 股占比只打印。`empty_check` 的日志种类是 `connectivity_check`，不计入 4 周。`status` 只读 JSONL。

## 令牌写入路径

会把字节写进令牌文件的位置：

| 位置 | 作用 |
|---|---|
| `research/schwab_oauth.py:94` | `_write_store` |
| `research/schwab_oauth.py:104` | `os.replace` |
| `research/schwab_oauth.py:138` | `save_app_credentials` 调用 `_write_store` |
| `research/schwab_oauth.py:143` | `save_token` |
| `research/schwab_oauth.py:154` | `save_token` 写回 |
| `research/schwab_oauth.py:175` | `client()` 把 `save_token` 交给库，刷新成功时写回 |
| `console/connect_schwab.py:58` | 重新授权时把 `save_token` 交给库 |
| `research/live_pilot/token_provider.py:190` | 兼容格式时调用 `_write_store` |
| `research/live_pilot/token_provider.py:192` | 假 JSON 存储的原子写 |
| `research/live_pilot/token_provider.py:323` | 刷新成功后保存 |

`schwab_oauth.client()` 的调用点是 `research/schwab_market_data.py:68`、`console/live_trading.py:128`、`console/intraday_engine.py:257`、`console/connect_schwab.py:62`。`pilot_cli.py` 不调用 `client()`。它在取令牌之前先跑 `preflight.evaluate`。那两项任务现在仍是 Ready，所以你直接跑对账会被拒绝，也就不会写令牌。

预检不能阻止计划任务自己启动。那些进程一旦跑起来，仍会走到 `client()`。`pilot_prep.ps1` 已写好，本次没有执行。在你运行它之前，不能说「全机只有 token_provider 会写」。

## 假服务器约定

嘉信开发者文档这次没有打开，下列路径标为未验证，按常见约定实现。测试里的假服务器用的就是这套约定：

- `GET /trader/v1/accounts/accountNumbers`
- `GET /trader/v1/accounts/{hash}?fields=positions`
- `GET /trader/v1/accounts/{hash}/orders`
- `POST /v1/oauth/token`，正文含 `grant_type=refresh_token`

正式代码把主机写死为 `api.schwabapi.com`。只有测试能把 `http://127.0.0.1:随机端口` 放进构造参数或 `oauth_refresh` 的参数。命令行、环境变量和配置文件都不能改主机。

## PostgreSQL 与防火墙

只读查看，没有修改。

`0.0.0.0:5432` 和 `::5432` 在听，进程属于本机 PostgreSQL。没有找到启用的、明确针对 5432 的入站防火墙规则。上一轮已看到 `listen_addresses = '*'`，而 `pg_hba.conf` 只允许 `127.0.0.1/32` 和 `::1/128`。套接字开在所有网卡上，认证规则不放行局域网。没有允许 5432 入站的专用防火墙规则。

## 测试

命令在 `F:\AI Quant`：

```text
python -m unittest discover -s tests -v
```

Python 3.12。82 项，112.251 秒，OK。

覆盖了：无 TTY 拒绝、短语错误拒绝、短语正确且假服务器可用时放行、首次连通、买入后一致、持仓不符、多出订单、缺预期文件、refresh 的 400/401 为 auth、连不上为 network、非 GET 到不了假服务器、重新授权后的第一次成功写成重登成功、两个进程并发只刷新一次、漏周后连续周数归零。

## 未验证

- 上面四条嘉信路径没有对上官方页面。
- refresh 大约 7 天仍是第三方说法，不是官方核对。
- 真实令牌文件没有打开，所以没有验证本机那份文件的到期字段。
- `pilot_prep.ps1` 没有运行，两项任务仍是 Ready。
- 碎股和整股限价是否被真实账户接受，仍未用官方文档或真实接口核对。
