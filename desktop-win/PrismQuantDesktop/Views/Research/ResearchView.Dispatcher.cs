using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class ResearchView
{
    private readonly TextBlock _txtDispState = KpiVal(), _txtDispMode = KpiSub(), _txtDispGen = KpiVal(), _txtDispTrials = KpiSub();
    private readonly TextBlock _txtCtaAudit = KpiVal(), _txtCtaAuditSub = KpiSub(), _txtShadowEq = KpiVal(), _txtShadowSteps = KpiSub();
    private readonly TextBlock _stageSource = KpiSub(), _dispLimits = KpiSub(), _txtShadowDecay = KpiSub(), _txtShadowRecipe = KpiSub();
    private readonly TextBlock _txtShadowMeta = new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Classes = { "muted" } };
    private readonly LineChartControl _shadowEqChart = new();
    private readonly SkiaMetricBars _asymTierBars = new() { PrimaryLegend = "计算配额 %", EmptyText = "暂无配额记录" };
    private readonly SkiaMarketGrid _stageGrid = new() { RowHeight = 32, AllowSort = false, EmptyText = "暂无运行记录" };
    private readonly SkiaMarketGrid _gridAsymFactors = new() { EmptyText = "尚未记录因子分组" };
    private readonly SkiaMarketGrid _gridShadowCands = new() { EmptyText = "暂无候选策略" };
    private readonly StackPanel _dispNotes = new() { Margin = new Thickness(14, 10), Spacing = UiScale.Gap };
    private readonly Button _btnDispAuto = DispatchButton("启用定时"), _btnDispOnce = DispatchButton("运行一次", "primary");
    private readonly Button _btnDispReview = DispatchButton("复核摘要"), _btnShadowToggle = DispatchButton("暂停模拟");
    private readonly Button _btnShadowStep = DispatchButton("前进一步"), _btnShadowCheck = DispatchButton("一致性检查");
    private readonly Button _btnShadowOffer = DispatchButton("提交候选"), _btnInspect = DispatchButton("查看详情");
    private readonly Button _btnApprove = DispatchButton("批准"), _btnReject = DispatchButton("驳回");
    private readonly Dictionary<string, Button> _factorActions = [];
    private readonly Dictionary<string, Control> _dispatchPages = [];
    private WorkspaceTabs _dispatchTabs = null!;
    private string _dispatchPage = "progress";
    private DispatcherTimer? _dispPollTimer;
    private int _dispatchRevision, _dispatchEpoch;
    private bool _dispatchLoading, _dispatchWriting;
    private JsonElement _dispatchStatus, _shadowStatus;
    private CandRow? _selectedShadowCand;
    private sealed record AsymFacRow(string Id, string Name, string Tier, string TierRaw, string Budget, string IcIcir,
        string PsiHl, string Reason, double? RawIc, bool ManualOverride, bool MissingMarks);
    private sealed record CandRow(string Id, string Name, string Metric, string Status, string Details, bool CanReject, string Package);
    private bool DispatcherCurrent => ResearchCurrent && IsVisible && _activeTab == "ai" && !_host.PrivacyMasked;

    private static Button DispatchButton(string label, string style = "ghost") =>
        new() { IsEnabled = false, Content = label, Classes = { style }, Padding = new Thickness(10, 4) };

    private Control BuildAiDispatcherPane()
    {
        static StackPanel Actions(params Control[] controls)
        {
            var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
            foreach (var control in controls) panel.Children.Add(control);
            return panel;
        }

        _btnDispOnce.Click += async (_, _) => await RunDispatcherNowAsync();
        _btnDispAuto.Click += async (_, _) => await ToggleDispatcherAutoAsync();
        _btnDispReview.Click += async (_, _) => await LlmDiagnoseAsync();
        _stageGrid.SetColumns(new("步骤", 110, kind: GridColKind.Text), new("状态", 72, kind: GridColKind.Text),
            new("耗时", 82, kind: GridColKind.Numeric), new("摘要", 0, 1, GridColKind.Text));
        var steps = UiFactory.BentoPane("运行步骤", _stageSource, _stageGrid);
        var notes = UiFactory.BentoPane("研究记录", new ScrollViewer { Content = _dispNotes });
        var progress = new Grid { ColumnDefinitions = new ColumnDefinitions("3*,2*"), ColumnSpacing = UiScale.Unit };
        Grid.SetColumn(notes, 1);
        progress.Children.Add(steps);
        progress.Children.Add(notes);
        _dispatchPages.Add("progress", progress);

        _btnShadowToggle.Click += async (_, _) => await PostShadowAsync("toggle");
        _btnShadowStep.Click += async (_, _) => await PostShadowAsync("step");
        _btnShadowCheck.Click += async (_, _) => await PostShadowAsync("parity-audit");
        _btnShadowOffer.Click += async (_, _) => await PostShadowAsync("promote-candidate");
        var shadow = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto,Auto"), Margin = new Thickness(12, 6), RowSpacing = UiScale.Unit };
        _txtShadowRecipe.FontSize = UiScale.Body;
        Grid.SetRow(_shadowEqChart, 1);
        Grid.SetRow(_txtShadowMeta, 2);
        Grid.SetRow(_txtShadowDecay, 3);
        shadow.Children.Add(_txtShadowRecipe);
        shadow.Children.Add(_shadowEqChart);
        shadow.Children.Add(_txtShadowMeta);
        shadow.Children.Add(_txtShadowDecay);
        _dispatchPages.Add("shadow", UiFactory.BentoPane("影子模拟净值", Actions(_btnShadowToggle, _btnShadowStep, _btnShadowCheck, _btnShadowOffer), shadow));

        _gridAsymFactors.SetColumns(new("因子", 128, kind: GridColKind.Symbol), new("分组", 84, kind: GridColKind.Text),
            new("配额 / 权重", 118, kind: GridColKind.Numeric), new("秩相关 / 信息比", 118, kind: GridColKind.Numeric),
            new("偏移 / 半衰期", 100, kind: GridColKind.Numeric), new("说明", 0, 1, GridColKind.Text));
        _gridAsymFactors.SelectionChanged += _ => UpdateDispatchActions();
        foreach (var (key, label) in new[] { ("pin_elite", "置于优选"), ("prune", "剔除"), ("revive", "恢复至挑战组"), ("clear", "取消指定") })
        {
            var button = DispatchButton(label);
            button.Click += async (_, _) =>
            {
                if (_gridAsymFactors.SelectedItem is AsymFacRow row) await PostAsymActionAsync(row.Id, key);
            };
            _factorActions.Add(key, button);
        }
        var pool = new Grid { ColumnDefinitions = new ColumnDefinitions("*,236"), ColumnSpacing = UiScale.Unit };
        var distribution = UiFactory.BentoPane("计算配额", _asymTierBars);
        Grid.SetColumn(distribution, 1);
        pool.Children.Add(UiFactory.BentoPane("因子分组", Actions([.. _factorActions.Values]), _gridAsymFactors));
        pool.Children.Add(distribution);
        _dispatchPages.Add("pool", pool);

        _gridShadowCands.SetColumns(new("候选策略", 0, 1, GridColKind.Text), new("模拟收益", 132, kind: GridColKind.Pnl),
            new("审批状态", 130, kind: GridColKind.Text), new("候选编号", 190, kind: GridColKind.Text));
        _gridShadowCands.SelectionChanged += item => { _selectedShadowCand = item as CandRow; UpdateDispatchActions(); };
        void Inspect()
        {
            if (DispatcherCurrent && _gridShadowCands.SelectedItem is CandRow row) _host.ShowCode(row.Name, row.Details);
        }
        _gridShadowCands.RowDoubleClicked += _ => Inspect();
        _btnInspect.Click += (_, _) => Inspect();
        _btnApprove.Click += async (_, _) => await DecideSelectedShadowCandidateAsync("approve");
        _btnReject.Click += async (_, _) => await DecideSelectedShadowCandidateAsync("reject");
        _dispatchPages.Add("approval", UiFactory.BentoPane("候选审批   ·   仅记录决定", Actions(_btnInspect, _btnReject, _btnApprove), _gridShadowCands));

        var kpis = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("研究调度", _txtDispState, _txtDispMode),
            UiFactory.KpiGlassCard("试验记录", _txtDispGen, _txtDispTrials),
            UiFactory.KpiGlassCard("上轮样本外收益", _txtCtaAudit, _txtCtaAuditSub),
            UiFactory.KpiGlassCard("影子模拟净值", _txtShadowEq, _txtShadowSteps));
        _dispatchTabs = new WorkspaceTabs([("progress", "调度进度"), ("shadow", "影子模拟"), ("pool", "因子池"), ("approval", "候选审批")],
            _dispatchPage, SwitchDispatchPage);
        var strip = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
        _dispLimits.VerticalAlignment = VerticalAlignment.Center;
        _dispLimits.HorizontalAlignment = HorizontalAlignment.Right;
        _dispLimits.Margin = new Thickness(12, 0);
        ToolTip.SetTip(_btnDispReview, "使用已完成的截面、因子或策略研究摘要进行复核，合成样本不参与");
        ToolTip.SetTip(_btnDispOnce, "按上方选择的市场和周期运行一次，使用调度服务配置的样本量");
        Grid.SetColumn(_dispLimits, 1);
        strip.Children.Add(_dispatchTabs);
        strip.Children.Add(_dispLimits);
        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*"), Margin = new Thickness(8, 6), RowSpacing = UiScale.Unit };
        var band = new Border { Child = strip, CornerRadius = UiScale.Medium, ClipToBounds = true,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBarBrush") };
        Grid.SetRow(band, 1);
        root.Children.Add(kpis);
        root.Children.Add(band);
        foreach (var (key, pane) in _dispatchPages)
        {
            pane.IsVisible = key == _dispatchPage;
            Grid.SetRow(pane, 2);
            root.Children.Add(pane);
        }
        return root;
    }

    private void SwitchDispatchPage(string key)
    {
        if (key == _dispatchPage || !_dispatchPages.TryGetValue(key, out var next)) return;
        _dispatchPages[_dispatchPage].IsVisible = false;
        _dispatchTabs.Select(_dispatchPage = key);
        next.IsVisible = true;
        MotionEngine.PlayTabCrossFade(next);
    }

    private static bool? DispatchFlag(JsonElement d, string key) =>
        d.TryProp(key, out var v) && v.ValueKind is JsonValueKind.True or JsonValueKind.False ? v.GetBoolean() : null;

    private static string ResearchPool(string value) => value switch
    {
        "tradfi" => "美股核心池", "tradfi_50" => "美股宽基池", "crypto" => "加密资产池",
        "crypto_broad" => "加密宽基池", "both" => "双市场轮换", _ => "市场待确认",
    };

    private void LeaveDispatcher()
    {
        _dispatchEpoch++;
        _dispatchRevision++;
        _dispatchLoading = false;
        _dispPollTimer?.Stop();
    }

    private async Task LoadAiDispatcherAsync(bool force)
    {
        if (!DispatcherCurrent || (!force && _dispatchLoading)) return;
        int version = ++_dispatchRevision;
        _dispatchLoading = true;
        Task<ApiResult> Read(string name) => _host.Api.GetSwrAsync("/api/research/" + name,
            TimeSpan.FromSeconds(3), force, suppressAuthEvent: true, timeoutSec: 25);
        try
        {
            var responses = await Task.WhenAll(Read("dispatcher/status"), Read("shadow/status"), Read("shadow/live-candidates"));
            if (_dispatchRevision != version || !DispatcherCurrent) return;
            JsonElement Data(int i) => responses[i].Ok && MarketChannel.Confirmed(responses[i].Data, "ok") ? responses[i].Data : default;
            ApplyDispatcherStatusPayload(Data(0));
            ApplyShadowStatusPayload(Data(1));
            ApplyShadowCandsPayload(Data(2));
            bool running = MarketChannel.Confirmed(_dispatchStatus, "running");
            bool waiting = MarketChannel.Confirmed(_dispatchStatus.GetObj("config"), "auto_enabled")
                || MarketChannel.Confirmed(_shadowStatus, "active");
            if (!running && !waiting) { _dispPollTimer?.Stop(); return; }
            if (_dispPollTimer == null)
            {
                _dispPollTimer = new DispatcherTimer();
                _dispPollTimer.Tick += async (_, _) =>
                {
                    if (!DispatcherCurrent) { _dispPollTimer?.Stop(); return; }
                    if (!_dispatchLoading && !_dispatchWriting && !_deciding) await LoadAiDispatcherAsync(true);
                };
            }
            _dispPollTimer.Interval = TimeSpan.FromSeconds(running ? 3 : 15);
            if (!_dispPollTimer.IsEnabled) _dispPollTimer.Start();
        }
        finally { if (version == _dispatchRevision) _dispatchLoading = false; }
    }

    private void ApplyDispatcherStatusPayload(JsonElement data)
    {
        var d = _dispatchStatus = MarketChannel.Confirmed(data, "ok") ? data : default;
        var cfg = d.GetObj("config");
        var evo = d.GetObj("evolution");
        var latest = d.GetObj("latest_report");
        var edfs = d.GetObj("edfs");
        var running = DispatchFlag(d, "running");
        var auto = DispatchFlag(cfg, "auto_enabled");
        var model = DispatchFlag(cfg, "use_llm");
        string mode = model is true ? "允许模型" : model is false ? "仅规则" : "模型设置未知";
        _txtDispState.Text = _host.PrivacyMasked ? "已隐藏" : Revision(d).Length == 0 ? "未核实" : running switch
        {
            true => "研究中", false when auto is true => "等待定时运行", false when auto is false => "定时已关", _ => "未核实",
        };
        _txtDispState.Foreground = UiFactory.ResBrush(running is true ? "AccentBrush" : "TextPrimaryBrush", "#8798AC");
        string pool = cfg.GetStr("market_mode") == "both" ? "双市场轮换" :
            $"{ResearchPool(cfg.GetStr("market_mode"))}  {cfg.GetStr("interval")}";
        _txtDispMode.Text = auto.HasValue ? $"{pool}  ·  {mode}" : "等待调度配置";
        _txtDispGen.Text = evo.GetDouble("generation") is double generation ? $"第 {generation:0} 轮" : "--";
        _txtDispTrials.Text = $"累计 {JsonExt.FmtNum(evo.GetDouble("cumulative_trials"), 0)} 次";
        var cta = latest.GetObj("cta_optimization");
        var ret = cta.GetDouble("oos_return_pct");
        bool synthetic = MarketChannel.Confirmed(latest.GetObj("warehouse"), "synthetic");
        _txtCtaAudit.Text = JsonExt.FmtPct(ret);
        _txtCtaAudit.Foreground = UiFactory.ResBrush(ret > 0 ? "GainBrush" : ret < 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        string source = synthetic ? "合成样本" : MarketChannel.Confirmed(latest, "diagnostic_only") ? "仅诊断" :
            latest.GetStr("market").Length > 0 ? ResearchPool(latest.GetStr("market")) : "来源未核实";
        _txtCtaAuditSub.Text = $"{source}  ·  夏普 {JsonExt.FmtNum(cta.GetDouble("oos_sharpe"), 2)}";
        _dispLimits.Text = Revision(d).Length == 0 ? "配置未核实，调度操作已停用" :
            $"定时周期  {cfg.GetStrOr("cycle_minutes", "--")} 分钟     每次  {cfg.GetStrOr("limit", "--")} 根     " +
            $"今日初筛  {edfs.GetStrOr("daily_l1_trials", "--")} / {edfs.GetStrOr("max_daily_l1_trials", "--")}     " +
            $"有效试验  {JsonExt.FmtNum(edfs.GetDouble("cumulative_effective_n"), 1)} 次" +
            (MarketChannel.Confirmed(edfs, "tripped") ? "     探索已熔断" : "");
        RenderStageReport(running == true ? d.GetObj("active_run") : latest, latest, running == true);
        ShowFactorPool(d.GetObj("asymmetric"));
        UpdateDispatchActions();
    }

    private static string DispatchTime(JsonElement item, string key = "finished_utc")
    {
        if (!item.TryProp(key, out var value) || value.ValueKind != JsonValueKind.String ||
            !value.TryGetDateTimeOffset(out var stamp) || value.GetString() is not { Length: >= 20 } iso ||
            iso[10] != 'T' || iso[^1] != 'Z' && iso[^6] is not ('+' or '-') || stamp > DateTimeOffset.UtcNow)
            return LocaleService.T("— 时间未知", "— Time unknown");
        return stamp.AtDisplayZone().ToString("yyyy-MM-dd HH:mm:ss zzz", System.Globalization.CultureInfo.InvariantCulture);
    }

    private void ShowDispatchHistory(JsonElement check, JsonElement events, JsonElement latest)
    {
        void Entry(string title, string value, string detail = "")
        {
            _dispNotes.Children.Add(new TextBlock { Text = $"{title}   {value}", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold,
                TextWrapping = TextWrapping.Wrap, Classes = { "mono" } });
            if (detail.Length > 0)
                _dispNotes.Children.Add(new TextBlock { Text = detail, TextWrapping = TextWrapping.Wrap, Classes = { "muted" } });
        }

        string reason = check.GetStr("status") switch
        {
            "completed" => LocaleService.T("检查完成", "Check completed"),
            "unchanged" => LocaleService.T("输入未变，跳过重复试验", "Same inputs, repeat trial skipped"),
            "revalidation" => LocaleService.T("核验依据已变，已隔离待复核", "Evidence changed, held for review"),
            "failed" => LocaleService.T("检查失败，未生成新报告", "Check failed, no new report"),
            "blocked" => LocaleService.T("检查受阻，未生成新报告", "Check blocked, no new report"),
            "stale" => LocaleService.T("行情未更新到最近周期，跳过旧数据", "Latest bars unavailable, old data skipped"),
            _ => LocaleService.T("检查结果未知", "Check result unknown"),
        };
        if (check.GetStr("market") is { Length: > 0 } market)
            reason = $"{LocaleService.Tr(ResearchPool(market))}  {check.GetStr("interval")}  ·  {reason}";
        Entry(LocaleService.T("最近检查时间", "Last check"), DispatchTime(check), reason);

        var tripped = DispatchFlag(events, "tripped");
        var paused = DispatchFlag(events, "exploration_suspended");
        int? pending = events.TryProp("pending_events", out var count) && count.ValueKind == JsonValueKind.Number &&
            count.TryGetInt32(out int n) && n >= 0 ? n : null;
        string queue = tripped is true ? LocaleService.T("探索已熔断", "Exploration halted") :
            paused is true ? LocaleService.T("新探索已暂停", "New exploration paused") :
            pending is > 0 ? LocaleService.T($"待处理 {pending} 条", $"{pending} pending") :
            pending == 0 && tripped is false && paused is false ? LocaleService.T("等待触发条件", "Awaiting trigger") :
            LocaleService.T("状态未知", "Unknown");
        string action = events.GetStr("last_action") switch
        {
            "triaged_no_tasks" => LocaleService.T("当次无核准任务", "No tasks approved"),
            "paper_drift_audited" => LocaleService.T("已核查模拟偏差", "Paper drift audited"),
            "funnel_executed" => LocaleService.T("已执行筛选", "Screening ran"),
            "tripped" => LocaleService.T("当次触发熔断", "Halt triggered"),
            _ => LocaleService.T("处理结果未知", "Outcome unknown"),
        };
        Entry(LocaleService.T("事件调度状态", "Event queue"), queue);
        Entry(LocaleService.T("上次调度事件", "Last event"), DispatchTime(events.GetObj("last_event"), "timestamp_utc"), action);
        Entry(LocaleService.T("最近完整报告", "Last full report"), DispatchTime(latest));
    }

    private void RenderStageReport(JsonElement run, JsonElement latest, bool running)
    {
        _stageSource.Text = run.ValueKind == JsonValueKind.Object ?
            $"{(running ? "当前" : "上轮")}  ·  {ResearchPool(run.GetStr("market", "market_mode"))}  {run.GetStr("interval")}" : "";
        _stageGrid.EmptyText = running ? "正在准备本次研究" : "暂无运行记录";
        _stageGrid.SetRows(run.GetArr("stages"), stage =>
        {
            string name = stage.GetStr("id") switch
            {
                "warehouse" => "样本检查", "cross_sectional" => "截面排名", "footprint" => "成交分布",
                "factor_tree" => "因子筛选", "regime" => "市场状态", "cta_opt" => "组合盲测",
                "llm_audit" => "结果复核", _ => stage.GetStrOr("label_cn", "未命名步骤"),
            };
            string status = stage.GetStr("status") switch
            {
                "pending" => "等待", "running" => "进行中", "done" => "已完成", "warn" => "需核对",
                "failed" => "失败", "skipped" => "跳过", _ => "--",
            };
            double? ms = stage.GetDouble("elapsed_ms");
            string time = ms is null || status is "等待" or "进行中" ? "--" : ms >= 1000 ? $"{ms / 1000:0.00} 秒" : $"{ms:0} 毫秒";
            return [name, status, time, status == "失败" ? "请检查研究服务日志" : stage.GetStr("summary_cn")];
        });
        _dispNotes.Children.Clear();
        ShowDispatchHistory(_dispatchStatus.GetObj("last_check"), _dispatchStatus.GetObj("edfs"), latest);
        void Note(string title, params string[] lines)
        {
            var body = string.Join("\n", lines.Where(l => !string.IsNullOrWhiteSpace(l)));
            if (body.Length == 0) return;
            _dispNotes.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
            _dispNotes.Children.Add(new TextBlock { Text = body, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 19 });
        }
        var warehouse = latest.GetObj("warehouse");
        if (warehouse.ValueKind == JsonValueKind.Object)
        {
            string source = DispatchFlag(warehouse, "synthetic") switch
            {
                true => "合成数据，仅供诊断", false => warehouse.GetStrOr("source", "来源待核实"), _ => "来源待核实",
            };
            Note($"{ResearchPool(latest.GetStr("market"))}  {latest.GetStr("interval")}",
                $"{source}  ·  {warehouse.GetStrOr("universe_size", "--")} 个标的  ·  {warehouse.GetStrOr("bar_count", "--")} 根");
        }
        static string[] Lines(JsonElement obj, string key) => obj.GetArr(key)
            .Where(x => x.ValueKind == JsonValueKind.String).Select(x => "•  " + x.GetString()).ToArray();
        var brief = latest.GetObj("plain_brief");
        var audit = latest.GetObj("ai_audit");
        Note("研究摘要", [brief.GetStr("headline_cn"), .. Lines(brief, "bullets_cn")]);
        Note(audit.GetStr("mode") == "llm" ? "模型复核" : "复核意见", audit.GetStr("headline"),
            audit.GetStr("edge_diagnosis"), audit.GetStr("overfit_and_cost"), audit.GetStr("regime_advice"));
        Note("待验证假设", Lines(audit, "next_math_hypotheses"));
        Note("风险检查", Lines(audit, "red_team_interrogation"));
        if (latest.ValueKind != JsonValueKind.Object && _dispatchStatus.ValueKind == JsonValueKind.Object)
            Note("等待研究报告", "运行完成后可查看样本来源、样本外表现和复核意见。");
    }

    private static AsymFacRow FactorRow(JsonElement f)
    {
        string tier = f.GetStr("tier");
        string name = tier switch { "elite" => "优选", "challenger" => "挑战", "probation" => "观察", "pruned" => "剔除", _ => "--" };
        bool manual = f.GetStr("manual_override") is "elite" or "pruned";
        double? ic = f.GetDouble("is_rank_ic");
        double? missing = f.GetDouble("unpriced_positions");
        bool incomplete = missing > 0 || f.GetStr("reason_en") == "INCOMPLETE_MARKS";
        return new(f.GetStr("id"), f.GetStr("name_cn", "name", "id"), manual ? "指定" + name : name, tier,
            $"{Rate(f.GetDouble("budget_share_pct"))} / {Rate(f.GetDouble("strategy_weight_pct"))}",
            $"{JsonExt.FmtNum(ic, 3)} / {JsonExt.FmtNum(f.GetDouble("is_rank_icir"), 2)}",
            $"{JsonExt.FmtNum(f.GetDouble("psi_median"), 3)} / {JsonExt.FmtNum(f.GetDouble("half_life_bars"), 1)}",
            incomplete ? missing > 0 ? $"缺少 {missing:0} 笔持仓估值" : "持仓估值不完整" : f.GetStr("reason_cn", "reason_en"),
            ic, manual, incomplete);
    }

    private void ShowFactorPool(JsonElement group)
    {
        var rows = group.GetArr("factors").Select(FactorRow).ToList();
        _gridAsymFactors.SetRows(rows, r => [r.Name, r.Tier, r.Budget, r.IcIcir, r.PsiHl, r.Reason]);
        var allocation = group.GetObj("budget_allocation");
        var bars = new List<MetricBarItem>();
        foreach (var (key, name) in new[] { ("elite", "优选"), ("challenger", "挑战"), ("probation", "观察"), ("pruned", "剔除") })
            if (allocation.GetDouble(key + "_pct") is double value)
                bars.Add(new MetricBarItem($"{name}  {rows.Count(r => r.TierRaw == key)}", value, $"{value:0.0}%"));
        _asymTierBars.SetItems(bars);
    }

    private void ApplyShadowStatusPayload(JsonElement data)
    {
        var s = _shadowStatus = MarketChannel.Confirmed(data, "ok") && !_host.PrivacyMasked ? data : default;
        bool deployed = s.GetStr("deployment_id").Length > 0 && s.GetObj("recipe").ValueKind == JsonValueKind.Object;
        bool current = deployed && MarketChannel.Confirmed(s, "state_current");
        var active = DispatchFlag(s, "active");
        string state = s.ValueKind != JsonValueKind.Object ? "状态未知" : !deployed ? "尚未部署" :
            !current || !active.HasValue ? "状态待核实" : active.Value ? "推演中" : "已暂停";
        var recipe = s.GetObj("recipe");
        _txtShadowRecipe.Text = !current ? state :
            $"{recipe.GetStr("label_cn", "id")}   ·   {state}   ·   {s.GetStr("deployment_id")}   ·   最近推进  {s.GetStrOr("last_step_utc", "--")}";
        ToolTip.SetTip(_txtShadowRecipe, _txtShadowRecipe.Text);
        _txtShadowEq.Text = current ? _host.MaskAmount(JsonExt.FmtUsd(s.GetDouble("equity_usd"))) : "--";
        _txtShadowSteps.Text = !current ? state :
            $"{state}  ·  {JsonExt.FmtPct(s.GetDouble("forward_return_pct"))}  ·  {s.GetStrOr("step_count", "--")} 步";
        var points = current ? s.GetArr("equity_curve") : [];
        var values = points.Select(p => p.GetDouble("equity") ?? double.NaN).ToList();
        var labels = points.Select((p, i) =>
        {
            string time = p.GetStr("t_utc", "ts", "utc", "t");
            return time.Length >= 16 ? time[5..16].Replace('T', ' ') : $"#{i + 1}";
        }).ToList();
        _shadowEqChart.EmptyText = _host.PrivacyMasked ? "影子模拟已隐藏" : !current ? state : "记录两次净值后显示曲线";
        _shadowEqChart.SetData(values.Count(double.IsFinite) >= 2
            ? [new ChartSeries("影子模拟净值", Color.Parse("#25BBA9"), values, true)] : [], labels, prefix: "$");
        var positions = s.GetArr("positions").Take(4).Select(p => $"{p.GetStr("symbol")} {Rate(p.GetDouble("weight_pct"))}");
        string holdings = !s.TryProp("positions", out var list) || list.ValueKind != JsonValueKind.Array ? "--" :
            list.GetArrayLength() > 0 ? string.Join("  ·  ", positions) + (list.GetArrayLength() > 4 ? $" 等 {list.GetArrayLength()} 项" : "") : "空仓";
        double? slip = s.GetObj("execution_stats").GetDouble("samples") > 0 ? s.GetObj("reality_gap").GetDouble("realized_slippage_bps") : null;
        _txtShadowMeta.Text = current ? $"模拟滑点  {JsonExt.FmtNum(slip, 1)} 基点     持仓  {holdings}" : "";
        var promo = s.GetObj("live_promotion");
        string decay = DispatchFlag(promo.GetObj("alpha_decay"), "decay_alert") switch
        {
            true => "衰减告警", false => "未触发衰减告警", _ => "暂无衰减评估",
        };
        var audit = s.GetObj("last_parity_audit");
        string verdict = audit.GetStr("verdict") == "VERIFIED_CLEAN" && MarketChannel.Confirmed(audit, "timing_verified")
            ? "一致性已核对" : "一致性待核实";
        _txtShadowDecay.Text = current ? $"{decay}     {verdict}     信号吻合  {Rate(audit.GetDouble("signal_agreement_pct"))}" +
            (MarketChannel.Confirmed(promo, "ready") ? "     可提交人工审批" : "     尚未满足候选条件") : "";
        UpdateDispatchActions();
    }

    private void ApplyShadowCandsPayload(JsonElement data)
    {
        var candidates = data.TryProp("live_candidates", out _) ? data.GetArr("live_candidates") : data.GetArr("candidates");
        var rows = candidates.Where(_ => !_host.PrivacyMasked).Select(c =>
        {
            var metrics = c.GetObj("shadow_metrics");
            bool pending = c.GetStr("status") == "pending_human_approval";
            string block = c.GetStr("review_block");
            string status = !pending ? c.GetStr("status") switch
            {
                "pending_approval" => "缺少核验记录",
                "approved" => "已批准", "rejected" => "已驳回", "deployed" => "已部署", _ => "状态未知",
            } : block switch
            {
                "LEGACY" => "缺少核验记录",
                "STALE_EVIDENCE" => "证据已变更",
                "GATE_NOT_PASSED" => "影跑未达标",
                "PREVIEW" => "仅预览",
                "" when MarketChannel.Confirmed(c, "preview_only") => "仅预览",
                "" when data.TryProp("live_candidates", out _) &&
                    (c.GetStr("evidence_id").Length == 0 || c.GetStr("package_id").Length == 0) => "缺少核验记录",
                "" => "待人工审批",
                _ => "请重新核验",
            };
            string id = c.GetStr("candidate_id", "id");
            string name = c.GetStr("label_cn", "name", "candidate_id");
            string ret = metrics.TryProp("forward_return_pct", out var profit) && profit.ValueKind == JsonValueKind.Number
                ? JsonExt.FmtPct(metrics.GetDouble("forward_return_pct")) : "—";
            string details = $"编号  {id}    {status}\n部署  {c.GetStr("deployment_id")}\n" +
                $"{ResearchPool(c.GetStr("market"))}  {c.GetStr("symbol")}   {c.GetStr("interval")}\n" +
                $"模拟收益  {ret}     回撤  {JsonExt.FmtPct(metrics.GetDouble("max_drawdown_pct"))}     {metrics.GetStrOr("step_count", "--")} 步\n\n" +
                c.GetStr("formula");
            if (pending && status != "待人工审批")
                details += "\n\n" + LocaleService.Tr("请重新核验") + "  ·  " + LocaleService.Tr("影子模拟");
            return new CandRow(id, name, ret, status, details, pending &&
                (status == "待人工审批" || DispatchFlag(c, "preview_only") is not false), c.GetStr("package_id"));
        }).ToList();
        _gridShadowCands.SetRows(rows, r => [r.Name, r.Metric, r.Status, r.Id]);
        _selectedShadowCand = _gridShadowCands.SelectedItem as CandRow;
        UpdateDispatchActions();
    }
}
