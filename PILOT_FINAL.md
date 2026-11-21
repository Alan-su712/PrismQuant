# 试点最终用法

本文件不改 `RUNBOOK_V2.md`、`PILOT_TOKEN_POLICY.md`、`PROMOTION_V2_2.md` 的原文。

冲突时，口径以 `PROMOTION_V2_1.md` 和 `PROMOTION_V2_2.md` 为准。下单和持有规则以 `RUNBOOK_V2.md` 为准。令牌只由 `research/live_pilot/token_provider.py` 读写。每周对账由你手动运行，不设新的计划任务。

## 1. 你先做的事

在嘉信网页确认有一个只放这 100 美元的小账户，授权时只勾选它。占位标的要能按整股下限价单。不要开碎股。然后由你在管理员 PowerShell 里运行 `pilot_prep.ps1`。助手不代跑。

## 2. 首次连通

1. 你本人运行 `python console\connect_schwab.py` 完成授权。不要把密钥或令牌写进仓库。
2. 在交互式终端运行 `python -m live_pilot.pilot_cli list_account`。确认短语是 `CONNECT-READONLY-LIST`。它只调用一次列出账户的接口。哈希只出现在终端。把它放进当前 PowerShell 会话的 `AIQ_PILOT_ACCOUNT_HASH`，不要 `setx`。
3. 若终端警告授权范围包含多个账户，重新授权并只勾选小账户。
4. 运行 `python -m live_pilot.pilot_cli empty_check`。确认短语是 `CONNECT-READONLY-` 加上哈希的末 4 位。这条日志是连通检查，不计入 4 周。

非交互终端不能确认，也没有绕过参数。

## 3. 买入

先按 `expected_state.template.json` 手写 `expected_state.json`。下单前 `fill_date` 留空；此时 `status` 会写「尚未成交，4 周未开始」，不计周。再在嘉信网页下限价单，买 1 股。成交后由你写入 `fill_date`，并在该文件 JSON 之后另起一行写变更说明。然后运行：

```text
python -m live_pilot.pilot_cli reconcile --expected expected_state.json --log pilot_reconcile.jsonl
```

## 4. 每周

第三方资料里 refresh 大约 7 天，官方页面这次没有核对，以你重新授权的结果为准。每周先重新授权，再 reconcile，再 `status`。在你自己的日历上设固定提醒。不要为对账建计划任务。授权失败后的第一次成功取令牌，以及检测到重授权后的第一次成功取令牌，都记入 v2(c)。`status` 会写明来源。

## 5. 满 4 周

只看 `status`。通过只表示允许开始设计受限发送口。不提高金额，也不构成策略验证。默认建议是不再写发送口，继续持有。LLM 输出不得成为下单输入，除非另有写死的上下限和人工确认。

## 6. 异常

令牌失败：终端会写「需要由本人运行 python console\connect_schwab.py 重新授权」。退出码不是 0。

对账不一致：退出码不是 0。停止，不要在网页上再下单，先对照预期文件。

预检拒绝：`AIQuant-V47-Forward` 或 `AIQuant-Console` 仍是 Ready 或 Running，或者那两个脚本还在跑。工具不停用它们。先运行 `pilot_prep.ps1`。

网络中断：不要连续重试去覆盖令牌。看日志类别是 network 还是 lock_timeout。锁超时说明另一个进程还拿着锁。

网页上出现没写进预期的订单：对账会报多出订单。不要用程序撤单。到嘉信网页核对，只处理这一只、数量 1 的占位单。

## 7. 结束与恢复

由你运行 `pilot_restore.ps1` 恢复那两项任务。平仓只在嘉信网页做，不用任何程序。
