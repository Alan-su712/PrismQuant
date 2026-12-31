using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckFactorChoice(ResearchView research, Offline offline)
    {
        var factor = Get<ComboBox>(research, "_cmbCsFactor");
        var inputs = factor.Items.OfType<ComboBoxItem>().Select(x => x.Tag?.ToString()).ToArray();
        Check(inputs.Contains("tsmom_multi") && inputs.Contains("orderflow_momentum") && !inputs.Contains("quality_lowvol"),
            "研究台仍传入服务端会静默替换的因子编号");
        var late = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        string Reply(JsonElement spec, double ic, string? id = null) => JsonSerializer.Serialize(new
        {
            ok = true, market = spec.GetStr("market"), interval = spec.GetStr("interval"),
            factor_id = id ?? spec.GetStr("factor_id"), forward_horizon = spec.GetNum("forward_horizon"),
            universe_size = 10, summary = new { oos_mean_ic = ic },
        });
        string Value() => Get<TextBlock>(research, "_csIc").Text ?? "";
        JsonElement first = default;
        offline.ResearchResponse = spec => { first = spec; return late.Task; };
        try
        {
            var stale = (Task)Call(research, "LoadCsAsync", true)!;
            Pump(60);
            offline.ResearchResponse = spec => Task.FromResult(Reply(spec, .081));
            factor.SelectedIndex = 1;
            Pump(100);
            late.TrySetResult(Reply(first, -.064));
            Finish(stale);
            Check(Value().Contains("0.081"), "先前因子的慢响应覆盖了当前因子");
            offline.ResearchResponse = spec => Task.FromResult(Reply(spec, .124, "wrong"));
            Finish((Task)Call(research, "LoadCsAsync", true)!);
            Check(!Value().Contains("0.124"), "接受了错因子的研究结果");
        }
        finally { offline.ResearchResponse = null; }
    }

    private static void CheckAccountStates(WorkstationHost host, Offline offline)
    {
        string Label(object view, string field) => Get<TextBlock>(view, field).Text ?? "";
        JsonElement Doc(object data) => JsonSerializer.SerializeToElement(data);
        var empty = Doc(new { });
        using var live = new LivePositionsView(host);
        var fixture = "{}";
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status" ? fixture : "{}");
        void RefreshLive()
        {
            Finish(live.RefreshAsync(false));
            Pump();
        }
        try
        {
            RefreshLive();
            Check(Label(live, "_heroNetLiq") == "--" && Label(live, "_mCash") == "--"
                && !Label(live, "_heroSub").Contains("实时"), "实盘账户缺失时显示零余额或实时同步");
            Check(!Get<StackPanel>(live, "_alertsStack").GetVisualDescendants().OfType<TextBlock>()
                .Any(t => t.Text?.Contains("健康") == true), "未收到实盘快照时仍声称风控健康");
            string Snapshot(string venue) => JsonSerializer.Serialize(new
            {
                risk_radar = new
                {
                    venue, market_track = "us_equity", read_only = true, generated_utc = "2026-01-10T10:11:12Z", account = new { liquidation_value_usd = 245.5, cash_balance_usd = 0 },
                    positions = new[] { new { symbol = "TEST", quantity = 1, last_price = 245.5 } }
                }
            });
            fixture = Snapshot(host.ActiveTradfiVenue);
            RefreshLive();
            Check(Label(live, "_heroNetLiq") == "$245.50" && Label(live, "_mCash") == "$0.00", "未保留实盘真实零值");
            Check(Label(live, "_heroPnlText") == "--" && !Label(live, "_mDiscSub").Contains("正常"), "缺失实盘盈亏或交易限制时补造数值");
            fixture = Snapshot("wrong");
            RefreshLive();
            Check(Label(live, "_heroNetLiq") == "--" && Get<SkiaMarketGrid>(live, "_posGrid").RowCount == 0, "错渠道实盘快照未被清除");
            fixture = Snapshot(host.ActiveTradfiVenue);
            RefreshLive();
            fixture = "{}";
            RefreshLive();
            Check(Label(live, "_heroNetLiq") == "--" && !Label(live, "_footerTotals").Contains('$'), "失败后残留持仓或虚构零金额");
            var positionsLive = Get<SkiaMarketGrid>(live, "_posGrid");
            string Radar(string channel, string track, string product, bool conflicting = false) => JsonSerializer.Serialize(new
            {
                risk_radar = new
                {
                    venue = channel, market_track = track, product_type = product, read_only = true,
                    account = new { venue = conflicting ? "elsewhere" : channel, liquidation_value_usd = 124.5,
                        cash_balance_usd = 0, total_cost_basis_usd = 0, total_open_pnl_usd = 124.5 },
                    positions = new[] { new { symbol = "SMALLUSDT", asset_type = "CRYPTO_SPOT", quantity = 2500,
                        last_price = .000724, market_value_usd = 1.81, open_pnl_usd = 1.81, avg_price = 0 } },
                },
            });
            foreach (var wrong in new[] { Radar(host.ActiveTradfiVenue, "crypto_spot", "spot"),
                Radar(host.ActiveTradfiVenue, "us_equity", "equity", true), Radar(host.ActiveTradfiVenue, "us_equity", "perpetual") })
            {
                fixture = wrong;
                RefreshLive();
                Check(positionsLive.RowCount == 0 && Label(live, "_heroNetLiq") == "--", "实盘页展示了产品或内层账户不匹配的快照");
            }
            fixture = Radar(host.ActiveCryptoVenue, "crypto_spot", "spot");
            Call(live, "SwitchVenue", host.ActiveCryptoVenue);
            Pump(90);
            RefreshLive();
            Check(positionsLive.RowCount == 1 && Cells(positionsLive, 0)[3] == "--" && Cells(positionsLive, 0)[6] == "--"
                && Label(live, "_heroPnlText") == "--", "现货缺少成本时将全部市值误作盈利");
            Check(positionsLive.RowCount == 1 && Cells(positionsLive, 0)[4] == "0.000724", "低价现货被舍入为零");
            host.TogglePrivacyMask();
            Check(positionsLive.RowCount == 0 && !Label(live, "_weightTopHint").Contains("SMALL")
                && !Label(live, "_footerSummary").Any(char.IsDigit), "隐匿时实盘持仓、占比或盈亏笔数仍可见");
            host.TogglePrivacyMask();
            Call(live, "SwitchVenue", "__all__");
            Pump(90);
            RefreshLive();
            Check(positionsLive.RowCount == 1 && Label(live, "_heroNetLiq") == "--" && Label(live, "_mCash") == "--"
                && Cells(positionsLive, 0)[7] == "--", "账户汇总缺少渠道仍给出总净值、合计现金或组合权重");
            fixture = Snapshot(host.ActiveTradfiVenue);
            string spotFixture = Radar(host.ActiveCryptoVenue, "crypto_spot", "spot");
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status"
                ? uri.Query.Contains(host.ActiveCryptoVenue) ? spotFixture : fixture : "{}");
            RefreshLive();
            Check(Label(live, "_heroNetLiq") == "$370.00" && Label(live, "_heroPnlText") == "--"
                  && positionsLive.RowCount == 2, "完整多账户净值、未知盈亏或组合行数异常");
        }
        finally { offline.ChannelResponse = null; }

        using var journal = new JournalView(host);
        void Audit(object data) => Call(journal, "ApplyLedgerPayload", empty, Doc(data));
        Audit(new { });
        Check(Label(journal, "_kpiChain") is "--" or "未核验" && Label(journal, "_kpiLedger") == "--", "空审计结果被标为已验证");
        Audit(new { ok = true, audit_chain = new { verify = new { valid = false, entries_checked = 6 } } });
        Check(Label(journal, "_kpiChain").Contains("异常"), "请求成功被误当作审计校验通过");
        Audit(new { ok = true, audit_chain = new { verify = new { valid = true, entries_checked = 17 } } });
        Check(Label(journal, "_kpiChain").Contains("17") && Label(journal, "_kpiChain").Contains("通过"), "审计记录数未取自实际校验结果");
        Audit(new { ok = true, audit_chain = new { verify = new { valid = true, entries_checked = 0 } } });
        Check(!Label(journal, "_kpiChain").Contains("通过"), "零条记录被标为已验证");
        Audit(new { ok = false, audit_chain = new { verify = new { valid = true, entries_checked = 50 } } });
        Check(!Label(journal, "_kpiChain").Contains("通过"), "审计失败回执中的嵌套字段被误报为正常");
        var eventsList = Get<SkiaMarketGrid>(journal, "_gridEvents");
        var details = Get<TextBox>(journal, "_detJsonBox");
        void Events(params object[] records) => Call(journal, "ApplyStatusEvents", Doc(new { events = records }));
        var fill = new { time = "2026-04-20T19:14:00Z", @event = "FILL",
            data = new { symbol = "AAPL", price = 187.32, message = "部分成交", account_number = "例子甲",
                metadata = new[] { new { apiKey = "例子乙" } }, reason = "Authorization: Bearer 例子丙" } };
        Events(new { time = "2026-04-20T19:14:00+00:00", @event = "venue_reload",
            data = new { from_venue = "binance", to_venue = "schwab", to_mode = "tradfi" } });
        Check(Label(journal, "_detTitle").StartsWith("渠道切换") && details.Text!.Contains("+00:00"), "渠道切换详情或时区转义错误");
        Events(fill);
        string detail = details.Text ?? "";
        Check(detail.Contains("部分成交") && !detail.Contains("例子") && !detail.Contains("\\u90E8")
            && !Get<string>(journal, "_selectedRawJson").Contains("例子"), "日志中的中文未正常渲染，或嵌套敏感信息进入复制内容");
        string brief = Cells(eventsList, 0)[3];
        Check(brief.Contains("AAPL") && brief.Contains("187.32") && !brief.Contains("数量") && !brief.EndsWith('·'),
            "成交摘要把缺失数量或空状态显示为空标签");
        Events(new { time = "2026-04-20T19:15:00Z", @event = "FEED", level = "ERROR", data = new { message = "行情中断" } });
        Check(Label(journal, "_kpiWarn") == "1", "事件本身的错误级别被普通事件名覆盖");
        Events(new { time = "2026-04-20T19:14:00Z", @event = "HEARTBEAT", data = new { } });
        Get<CheckBox>(journal, "_chkHeartbeat").IsChecked = true;
        Check(eventsList.RowCount == 1 && !Cells(eventsList, 0)[3].Contains("正常")
            && !Cells(eventsList, 0)[3].Contains("paper") && !Cells(eventsList, 0)[3].Contains("关闭"),
            "空心跳被标为模拟、正常或已关闭急停");
        Events(fill, new { time = "2026-04-20T12:30:00-04:00", @event = "SIGNAL", data = new { symbol = "MSFT" } });
        Check(Cells(eventsList, 0)[3].Contains("AAPL"), "不同时区的事件未按实际发生时刻排序");
        host.TogglePrivacyMask();
        Check(eventsList.RowCount == 0 && string.IsNullOrEmpty(details.Text) && !Get<Button>(journal, "_copyEvent").IsVisible,
            "隐匿期间事件时间、类型或复制内容仍然可见");
        host.TogglePrivacyMask();
        Check(eventsList.RowCount == 2, "退出隐匿后日志没有恢复");
        string[] Exports() => Directory.GetFiles(DesktopPaths.ExportsDir, "prismquant_compliance_audit_*.json");
        var before = Exports();
        Call(journal, "ExportCurrentLogs");
        var created = Exports().Except(before).ToArray();
        string exported = created.Length == 1 ? File.ReadAllText(created[0]) : "";
        Check(exported.Contains("部分成交") && !exported.Contains("例子") && exported.Contains("已脱敏"),
            "导出文件含嵌套敏感信息或中文不可读");
        host.TogglePrivacyMask();
        Call(journal, "ExportCurrentLogs");
        Check(Exports().Length == before.Length + 1, "隐匿期间仍导出了运行事件");
        host.TogglePrivacyMask();

        var zone = typeof(JournalView).Assembly.GetType("PrismQuantDesktop.Services.DisplayClock")!.GetMethod("Select")!;
        void SelectTimeZone(string name) => zone.Invoke(null, new object[] { name });
        try
        {
            SelectTimeZone("America/New_York");
            Events(new { time = "2026-03-08T06:59:59Z", @event = "BEFORE" }, new { time = "2026-03-08T07:00:00Z", @event = "AFTER" });
            Check(Cells(eventsList, 0)[0].EndsWith("03:00:00") && Cells(eventsList, 1)[0].EndsWith("01:59:59"),
                "美东夏令时切换前后标签错误");
            SelectTimeZone("Asia/Shanghai");
            Events(fill);
            Check(Cells(eventsList, 0)[0] == "2026-04-21 03:14:00", "北京时区跨日的运行记录时间错误");
            SelectTimeZone("UTC");
            Events(fill);
            Check(Cells(eventsList, 0)[0] == "2026-04-20 19:14:00", "切换统一时间后列表未刷新");
        }
        finally { SelectTimeZone(""); }
        using var risk = new RiskVaultView(host);
        void Risk(object data) => Call(risk, "ApplyRiskSnapshot", Doc(data), empty, empty, empty, empty, empty, empty);
        var corr = Get<SkiaMatrixHeatmap>(risk, "_corrHeatmap");
        var pairs = new { labels = new[] { "A", "B" }, values = new[] { new[] { 1d, -.45 }, new[] { -.45, 1d } } };
        void Correlation(object matrix) => Call(risk, "ApplyRiskSnapshot", empty, empty, empty, empty, empty,
            Doc(new { ok = true, source = "actual_ledger_only", risk_model_available = true, cov_available = true,
                risk_metrics = new { available = true }, correlation_matrix = matrix,
                accounts = new[] { new { market = "tradfi", venue = host.ActiveTradfiVenue, source = "tradfi_paper",
                    mode = "paper", nav_usd = 350, gross_usd = 300, net_usd = 205 } } }), empty);
        Correlation(pairs);
        Check(Get<string[]>(corr, "_rowLabels").SequenceEqual(["A", "B"]) && Get<double[,]>(corr, "_values")[0, 1] == -.45,
            "相关性矩阵丢失标签或负相关数值");
        Correlation(new { pairs.labels, values = new[] { new[] { 1d, 0d }, new[] { 1d } } });
        Check(Get<string[]>(corr, "_rowLabels").Length == 0, "缺列的矩阵被补零或沿用旧数据");
        Risk(new { overall = new { level = "ok" }, exposures = new[] { new { symbol = "TEST", source = "watchlist", weight_pct = 0 } } });
        Check(Get<SkiaMarketGrid>(risk, "_gridExp").RowCount == 0, "风控将自选占位数据视为真实持仓");
        Risk(new { overall = new { kill_switch = true } });
        Check(Label(risk, "_hdrTitle").Contains("紧急停止"), "应急停机被空评分覆盖");
        Risk(new { });
        Check(!Label(risk, "_hdrSub").Contains("正常") && Label(risk, "_kDd") == "--" && Label(risk, "_kConc") == "--", "未知风控显示正常、零回撤或零集中度");
        Check(Label(risk, "_kVault") == "--" && !Label(risk, "_txtReconcileMeta").Contains("RECONCILED"), "金库或对账把缺少回执当成成功");
        var recon = Get<SkiaMarketGrid>(risk, "_gridReconcile");
        var held = Get<SkiaMarketGrid>(risk, "_gridExp");
        void Ledger(object analytics, object? report = null) => Call(risk, "ApplyRiskSnapshot",
            empty, empty, empty, empty, empty, Doc(analytics), Doc(report ?? new { }));
        Ledger(PredictionSample());
        Check(held.RowCount == 1 && Label(risk, "_hdrSub").Contains("预测") && !Label(risk, "_hdrSub").Contains("嘉信")
              && Get<SkiaDonutGauge>(risk, "_allocDonut").IsVisible, "独立预测持仓被标为券商账户或未显示资产构成");
        var checkRows = new object[]
        {
            new { domain = "US Equities (Paper)", venue = "Local Paper Engine", local_nav_usd = 127.50, local_positions = 0, status = "UNVERIFIED" },
            new { domain = "US Equities (Live)", venue = host.ActiveTradfiVenue, account_venue = host.ActiveTradfiVenue, mode = "live", venue_nav_usd = 0, venue_positions = 0, status = "UNVERIFIED" },
            new { domain = "Crypto Perps", venue = "Alpha-X", status = "UNAVAILABLE" },
            new { domain = "US Equities (Live)", venue = "other", account_venue = "other", mode = "live", venue_nav_usd = 512, status = "MATCHED" },
        };
        Ledger(new { }, new { ok = true, rows = checkRows });
        Check(recon.RowCount >= 3 && Cells(recon, 0)[2] == "$127.50" && Cells(recon, 0)[3] == "--"
              && Cells(recon, 0)[5] == "0 / --" && Cells(recon, 0)[6] == "单边快照", "本地单边对账被吞掉或误标一致");
        Check(recon.RowCount >= 3 && Cells(recon, 1)[2] == "--" && Cells(recon, 1)[3] == "$0.00"
              && Cells(recon, 1)[6] == "单边快照" && Cells(recon, 2)[6] == "不可用", "零净值、缺失快照及无证据状态混淆");
        Check(!Enumerable.Range(0, recon.RowCount).Any(i => Cells(recon, i).Any(v => v.Contains("512"))), "对账显示了其他券商实盘");
        object Pair(string status) => new { domain = "US Equities (Paper)", venue = "Local Paper Engine",
            account_venue = host.ActiveTradfiVenue, mode = "paper",
            local_nav_usd = 100, venue_nav_usd = 100, local_positions = 1, venue_positions = 1, drift_bps = 0, status };
        Ledger(new { }, new { ok = true, rows = new[] { Pair("UNVERIFIED"), Pair("MATCHED"), Pair("DRIFT") } });
        Check(recon.RowCount == 3 && Cells(recon, 0)[6] == "待核实" && Cells(recon, 1)[6] == "一致"
              && Cells(recon, 2)[6] == "有差异", "双侧数值相同覆盖了服务端未核实或差异状态");
        Ledger(new { }, new { ok = false, rows = new[] { Pair("MATCHED") } });
        Check(recon.RowCount == 0, "对账接口明确失败时仍接受行数据");
        var equity = new { market = "tradfi", venue = host.ActiveTradfiVenue, mode = "paper", source = "tradfi_paper",
            nav_usd = 100, cash_usd = 0, gross_usd = 76, net_usd = 76 };
        var coin = new { market = "crypto", venue = host.ActiveCryptoVenue, mode = "live", source = "alpha_x",
            nav_usd = 200, cash_usd = 120, gross_usd = 80, net_usd = -80 };
        var analytics = new
        {
            ok = true, source = "actual_ledger_only", accounts = new object[] { equity, coin },
            euler_risk_contributions = new object[]
            {
                new { equity.market, equity.venue, equity.mode, equity.source, symbol = "MSFT", weight_pct = 76, unrealized_pnl_usd = 0 },
                new { coin.market, coin.venue, coin.mode, coin.source, symbol = "SOLUSDT", weight_pct = 40 },
                new { coin.market, venue = "elsewhere", coin.mode, coin.source, symbol = "WRONG", weight_pct = 99 },
                new { coin.market, coin.venue, mode = "paper", coin.source, symbol = "OTHER", weight_pct = 87 },
            },
            exposure = new { gross_leverage = 1.5, net_leverage = .5 },
            pnl_explain = new { price_delta_usd = 122 },
        };
        Ledger(analytics, new { ok = true, rows = checkRows });
        Check(held.RowCount == 2 && Cells(held, 0)[1].Contains("模拟") && Cells(held, 0)[3] == "$0.00"
              && Cells(held, 1)[1].Contains("实盘") && Cells(held, 1)[3] == "--", "分账户敞口未核对来源、模式或零盈亏");
        Check(Label(risk, "_kGrossNet") == "--" && !Label(risk, "_txtPnlExplain").Contains("122"), "混合模拟与实盘账户被计为一个组合");
        var ledgers = Get<SkiaMarketGrid>(risk, "_gridAccounts");
        var moves = Get<SkiaMarketGrid>(risk, "_gridMoves");
        Check(ledgers.RowCount == 2 && Cells(ledgers, 0)[3] == "$0.00" && Cells(ledgers, 1)[6] == "-40.0%",
            "账户现金为零或净空头被误判");
        Check(moves.RowCount == 2 && Cells(moves, 0)[1] == "-$3.80" && Cells(moves, 1)[1] == "$4.00"
            && Cells(moves, 1)[6] == "-$4.00", "分账户线性试算忽略净空方向或混入其他账户");
        host.TogglePrivacyMask();
        Check(held.RowCount == 0 && recon.RowCount == 0 && Label(risk, "_kConc") == "--", "隐匿后仍可推断持仓及账户信息");
        Check(ledgers.RowCount == 0 && moves.RowCount == 0, "账户净值或敏感度未随隐匿一起隐藏");
        host.TogglePrivacyMask();
        Check(held.RowCount == 2 && recon.RowCount >= 3, "解除隐匿后分账户表未恢复");
        Call(risk, "ApplyRiskSnapshot", empty, empty, empty, empty,
            Doc(new { system = new { venue = host.ActiveTradfiVenue }, status = new { equity = 100,
                positions = new { WRONG = new { qty = 5, mark_price = 1 } } } }), empty, empty);
        Check(held.RowCount == 0, "缺少执行模式的账户被当作模拟盘");
        Ledger(new { ok = true, source = "actual_ledger_only", accounts = new object[]
        {
            new { market = "prediction", venue = "polymarket", mode = "paper", source = "polymarket_paper", nav_usd = 250, net_usd = 25 },
            new { coin.market, coin.mode, coin.source, coin.venue, nav_usd = 0 },
            new { equity.market, equity.mode, equity.source, venue = "other", nav_usd = 184, net_usd = 90 },
        } });
        Check(ledgers.RowCount == 2 && moves.RowCount == 0 && Cells(ledgers, 1)[2] == "$0.00"
            && Cells(ledgers, 1)[5] == "--", "缺敞口、预测合约或错渠道金额进入线性试算");
        int attempts = 0;
        var pane = Get<object>(risk, "_vault");
        var password = Get<TextBox>(pane, "_password");
        var otp = Get<TextBox>(pane, "_otp");
        var security = new { ok = true, vault = new { enrolled = true, @sealed = true, emergency_locked = false } };
        var discipline = new { observation_window = new { active = true, started_utc = "2025-11-18T10:00:00Z", target_days = 14 } };
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
        {
            "/api/security/status" => JsonSerializer.Serialize(security),
            "/api/survival/discipline" => JsonSerializer.Serialize(discipline),
            _ => "{}",
        });
        offline.ActionResponse = (_, _) =>
        {
            attempts++;
            return new() { Content = new StringContent("{\"ok\":false}") };
        };
        try
        {
            Finish(risk.RefreshAsync(false));
            password.Text = "测试占位";
            otp.Text = "";
            Finish((Task)Call(pane, "ChangeAsync", false)!);
            Check(attempts == 0, "缺少动态码时已向金库发出解锁请求");
            password.Text = "测试占位";
            otp.Text = "占位";
            host.TogglePrivacyMask();
            Check(string.IsNullOrEmpty(password.Text) && string.IsNullOrEmpty(otp.Text), "隐匿时金库输入未清除");
            host.TogglePrivacyMask();
            attempts = 0;
            Finish((Task)Call(risk, "ObsActionAsync", "start")!);
            Check(attempts == 0, "重复启动中断了现有观察期");
            Call(risk, "ApplyRiskSnapshot", empty, Doc(new { ok = false, vault = new { enrolled = true, @sealed = false } }),
                empty, empty, empty, empty, empty);
            Check(Label(risk, "_kVault") == "--", "失败回执被解读为金库已经解锁");
        }
        finally { offline.ChannelResponse = null; offline.ActionResponse = null; }
    }

    private static object PredictionSample() => new
    {
        ok = true, source = "actual_ledger_only",
        accounts = new[] { new { market = "prediction", venue = "polymarket", mode = "paper", source = "polymarket_paper", nav_usd = 1000, cash_usd = 900 } },
        euler_risk_contributions = new[] { new { market = "prediction", venue = "polymarket", mode = "paper", source = "polymarket_paper", symbol = "SAMPLE", weight_pct = 10 } },
    };
}
