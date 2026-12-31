using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Research;

public sealed class AlphaForgeRigorPanel : UserControl
{
    private const int SampleBars = 160, Horizon = 1, FeeBps = 5;
    private readonly WorkstationHost _host;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly TextBox _formulaBox = UiFactory.MakeInput("输入因子表达式", mono: true);
    private readonly ComboBox _marketBox = UiFactory.MakeCombo([("美股", "tradfi"), ("加密", "crypto")], 86, 0);
    private readonly ComboBox _intervalBox = UiFactory.MakeCombo([("1 小时", "1h"), ("15 分钟", "15m"), ("4 小时", "4h"), ("日线", "1d")], 98, 0);
    private readonly TextBlock _kPboGate = Metric(), _kGraveyard = Metric(), _kTrials = Metric(), _kArenaSlots = Metric();
    private readonly TextBlock _verdictTxt = Note(), _arenaFootTxt = Note();
    private readonly TextBlock _verifyDetailTxt = Detail(), _autopsyDetailTxt = Detail();
    private readonly Button _verify = new() { Content = "检验公式", Classes = { "primary" } };
    private readonly Button _diagnose = new() { Content = "样本内诊断", Classes = { "ghost" } };
    private readonly Button _enroll = new() { Content = "加入模拟比较", Classes = { "ghost" } };
    private readonly Button _step = new() { Content = "推进一期", Classes = { "ghost" } };
    private readonly SkiaMarketGrid _graveGrid = new() { FitRowHeight = (float)UiScale.Control, HeaderHeight = (float)UiScale.DenseRow, IsVisible = false };
    private readonly SkiaMarketGrid _arenaGrid = new() { FitRowHeight = (float)UiScale.Control, HeaderHeight = (float)UiScale.DenseRow };
    private readonly WorkspaceTabs _tabs;
    private readonly TextBlock _comparison = Detail(), _diagnosis = Note(), _progressTitle = Note();
    private readonly TextBlock _spreadTitle = Title("相对等权基准"), _spread = Metric(), _sampleCount = Metric(), _enrollHint = Note();
    private readonly ProgressBar _progress = new() { Minimum = 0, MinWidth = 0, Height = UiScale.Gap };
    private readonly Grid _signals = new(), _costs = new(), _analysis;
    private readonly StackPanel _examples = new() { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
    private readonly Grid _sampleSummary = new() { ColumnDefinitions = new ColumnDefinitions("*,*,*,*"),
        Margin = UiScale.PanelPadding, IsVisible = false };
    private readonly SkiaMetricBars _returns = new() { Bidirectional = true, MinimumScale = 1 };
    public void ApplyTheme(bool light) => _returns.IsLightTheme = light;
    private JsonElement _overview;
    private int _read, _revision;
    private bool _eligible, _busy;
    private bool Current => DesktopCacheService.SessionVersion == _session && !_host.PrivacyMasked;
    private string Formula => _formulaBox.Text?.Trim() ?? "";
    private string Market => UiFactory.GetComboTag(_marketBox, "tradfi");
    private string Interval => UiFactory.GetComboTag(_intervalBox, "1h");
    private static TextBlock Metric() => new() { Text = "--", TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private static TextBlock Note() => new() { FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center, Classes = { "muted" } };
    private static TextBlock Detail() => new() { TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Caption, LineHeight = UiScale.Value };

    private static Grid Row(string widths, params Control[] children)
    {
        var grid = new Grid { ColumnDefinitions = new ColumnDefinitions(widths), ColumnSpacing = UiScale.Gap };
        foreach (var child in children)
        {
            Grid.SetColumn(child, grid.Children.Count);
            grid.Children.Add(child);
        }
        return grid;
    }

    private static TextBlock Title(string text) => new() { Text = text, FontSize = UiScale.Label,
        FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };

    private static void Readings(Grid grid, params (string Name, string Value)[] items)
    {
        grid.Children.Clear();
        grid.IsVisible = items.Length != 0;
        foreach (var (name, value) in items)
        {
            var label = Note();
            label.Text = name;
            var number = Metric();
            number.Text = value;
            var cell = new StackPanel { Spacing = UiScale.Unit, Children = { label, number } };
            Grid.SetColumn(cell, grid.Children.Count);
            grid.Children.Add(cell);
        }
    }

    private static Border Report(string name, string icon, TextBlock state, Grid readings, TextBlock detail)
    {
        readings.ColumnDefinitions = new ColumnDefinitions("*,*,*");
        readings.ColumnSpacing = UiScale.Gap;
        state.FontWeight = FontWeight.SemiBold;
        var tag = new Border { Padding = UiScale.SegmentPadding, CornerRadius = UiScale.Small, Child = state };
        tag[!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceGroupBrush");
        var heading = Row("Auto,*,Auto", UiFactory.MakeIcon(icon), Title(name), tag);
        return new Border { Classes = { "bento-pane" }, Padding = UiScale.PanelPadding,
            Child = new StackPanel { Spacing = UiScale.Inset, Children = { heading, readings, detail } } };
    }

    public AlphaForgeRigorPanel(WorkstationHost host)
    {
        _host = host;
        _formulaBox.Text = "ret_5";
        _formulaBox.TextChanging += (_, _) => ResetResults();
        _marketBox.SelectionChanged += (_, _) => ResetResults();
        _intervalBox.SelectionChanged += (_, _) => ResetResults();
        _verify.Click += async (_, _) => await RunVerifyFormulaAsync();
        _diagnose.Click += async (_, _) => await RunAutopsyAsync();
        _enroll.Click += async (_, _) => await RunEnrollArenaAsync();
        _step.Click += async (_, _) => await RunStepArenaAsync();
        _examples.Children.Add(Title("示例"));
        foreach (var (name, expr) in new[] { ("五期动量", "ret_5"), ("截面标准化", "cs_zscore(ret_5)"), ("反转", "cs_rank(-ret_1)"),
            ("风险残差", "cs_zscore(resid_ret_20)"), ("前视偏差示例", "ts_delay(ret_1, -1)") })
        {
            var b = new Button { Content = name, Tag = expr, Classes = { "seg" }, FontSize = UiScale.Caption, MinHeight = UiScale.DenseRow, Padding = UiScale.SegmentPadding };
            ToolTip.SetTip(b, expr);
            b.Click += (_, _) => PrefillFormula(expr);
            _examples.Children.Add(b);
        }
        foreach (var button in new[] { _verify, _diagnose, _enroll }) button.MinHeight = UiScale.Control;
        var input = Row("Auto,Auto,*,Auto,Auto,Auto,Auto", UiFactory.MakeIcon("IconCode", UiScale.Value),
            Title("因子公式"), _formulaBox, _marketBox, _intervalBox, _verify, _diagnose);
        var examples = Row("Auto,*,Auto", _examples, _enrollHint, _enroll);
        _enrollHint.HorizontalAlignment = HorizontalAlignment.Right;
        _enrollHint.TextWrapping = TextWrapping.Wrap;
        var setup = new Border { Classes = { "bento-pane" }, Padding = UiScale.PanelPadding,
            Child = new StackPanel { Spacing = UiScale.Gap, Children = { input, examples } } };
        var reports = Row("*,*", Report("信号可靠性", "IconShield", _verdictTxt, _signals, _verifyDetailTxt),
            Report("成本与风险", "IconMarket", _diagnosis, _costs, _autopsyDetailTxt));
        var gates = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("过拟合上限  /  修正夏普置信度", _kPboGate),
            UiFactory.KpiGlassCard("模拟席位  /  比较门槛", _kArenaSlots),
            UiFactory.KpiGlassCard("有效试验  /  研究轮次", _kTrials),
            UiFactory.KpiGlassCard("剔除公式  /  重复拦截", _kGraveyard));

        _arenaGrid.SetColumns(new("位置", 110), new("候选策略", 0, 1), new("期数", 68, kind: GridColKind.Numeric),
            new("净值 · 美元", 130, kind: GridColKind.Numeric), new("累计收益", 110, kind: GridColKind.Pnl),
            new("检验值 z", 106, kind: GridColKind.Numeric), new("滑点 · 基点", 106, kind: GridColKind.Numeric), new("状态", 105, kind: GridColKind.Badge));
        _graveGrid.SetColumns(new("指纹", 146), new("原因", 145), new("表达式", 0, 1), new("拦截次数", 110, kind: GridColKind.Numeric));
        _graveGrid.RowDoubleClicked += row =>
        {
            if (Current && row is JsonElement r && r.GetStr("sample_formula") is { Length: > 0 } expr) PrefillFormula(expr);
        };
        _tabs = new WorkspaceTabs([("arena", "模拟比较"), ("grave", "剔除记录")], "arena", SelectTab);
        var refresh = new Button { Content = "刷新", Classes = { "ghost" } };
        refresh.Click += async (_, _) => await RefreshAsync(true);
        var bar = Row("*,Auto,Auto,Auto", _tabs, _arenaFootTxt, _step, refresh);
        bar.Margin = new Thickness(UiScale.Gap, UiScale.Unit);
        _spread.FontSize = UiScale.Title;
        var spreadArea = Row("*", _spread);
        _returns.VerticalAlignment = VerticalAlignment.Center;
        spreadArea.Children.Add(_returns);
        var relative = new StackPanel { Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center,
            Children = { _spreadTitle, spreadArea } };
        _progress[!ProgressBar.ForegroundProperty] = UiFactory.DynRes("AccentBlueBrush");
        var progress = new StackPanel { Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center,
            Children = { Row("*,Auto", _progressTitle, _sampleCount), _progress, _comparison } };
        _analysis = Row("*,*", relative, progress);
        _analysis.Margin = UiScale.PanelPadding;
        var comparison = new Border { Classes = { "bento-pane" },
            Child = new StackPanel { Children = { bar, _analysis, _arenaGrid, _graveGrid, _sampleSummary } } };
        var body = new StackPanel { Spacing = UiScale.Gap, Children = { reports, comparison, gates } };
        SizeChanged += (_, e) =>
        {
            bool roomy = e.NewSize.Height >= UiScale.Compact + UiScale.Rail;
            UpdateSampleSummary();
            body.Spacing = roomy ? UiScale.Inset : UiScale.Gap;
            setup.Padding = roomy ? new Thickness(UiScale.Section) : UiScale.PanelPadding;
            foreach (var card in reports.Children.OfType<Border>())
            {
                card.Padding = roomy ? new Thickness(UiScale.Group) : UiScale.PanelPadding;
                if (card.Child is StackPanel content) content.Spacing = roomy ? UiScale.Section : UiScale.Inset;
            }
            _analysis.Margin = roomy ? new Thickness(UiScale.Group, UiScale.Section) : UiScale.PanelPadding;
            relative.Spacing = progress.Spacing = roomy ? UiScale.Inset : UiScale.Gap;
            gates.Padding = roomy ? new Thickness(0, UiScale.Gap) : default;
        };
        var scroll = new ScrollViewer { Content = body };
        Grid.SetRow(scroll, 1);
        Content = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Gap,
            Children = { setup, scroll } };
        MaskChanged(_host.PrivacyMasked);
    }

    private void SelectTab(string key)
    {
        _tabs.Select(key);
        _analysis.IsVisible = _arenaGrid.IsVisible = _step.IsVisible = key == "arena";
        _graveGrid.IsVisible = key == "grave";
        UpdateSampleSummary();
        UpdateCaption();
        MotionEngine.PlayTabCrossFade(_arenaGrid.IsVisible ? _arenaGrid : _graveGrid);
    }

    public void PrefillFormula(string formula)
    {
        if (Current && !string.IsNullOrWhiteSpace(formula)) _formulaBox.Text = formula.Trim();
    }

    internal void SetSample(string formula, string market, string interval)
    {
        _marketBox.SelectedIndex = market.StartsWith("crypto", StringComparison.Ordinal) ? 1 : 0;
        _intervalBox.SelectedIndex = interval switch { "15m" => 1, "4h" => 2, "1d" => 3, _ => 0 };
        PrefillFormula(formula);
    }

    private bool CrossSection => Formula.Contains("cs_", StringComparison.OrdinalIgnoreCase);

    private void UpdateCaption() => _arenaFootTxt.Text = !Current ? "已隐匿"
        : _graveGrid.IsVisible ? "双击记录带入公式" : ArenaVersion(_overview) == null ? "未核实模拟状态" : "仅模拟，不会下单";

    internal void Deactivate()
    {
        ++_read;
        ++_revision;
        if (_busy) ResetResults();
    }

    internal void MaskChanged(bool masked)
    {
        Deactivate();
        _formulaBox.IsVisible = !masked;
        ResetResults();
        RenderOverview(default);
        if (!masked && IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null) _ = RefreshAsync(true);
    }

    private void ResetResults()
    {
        ++_revision;
        _eligible = false;
        _verdictTxt[!TextBlock.ForegroundProperty] = UiFactory.DynRes("TextSecondaryBrush");
        _diagnosis[!TextBlock.ForegroundProperty] = UiFactory.DynRes("TextSecondaryBrush");
        _verdictTxt.Text = Current ? "待检验" : "已隐匿";
        _diagnosis.Text = Current ? "待诊断" : "已隐匿";
        foreach (var b in _examples.Children.OfType<Button>())
            UiFactory.SetExclusiveClass(b, "seg-active", "seg", Current && Formula == b.Tag as string);
        Readings(_signals, ("请求样本", $"{SampleBars} 根"), ("预测跨度", $"{Horizon} 期"), ("公式类型", CrossSection ? "截面" : "单标的"));
        Readings(_costs, ("诊断范围", "前 70%"), ("交易费用", $"{FeeBps} 基点"), ("尾部风险", "最差 5%"));
        _signals.IsVisible = _costs.IsVisible = Current;
        _verifyDetailTxt.Text = Current ? "检查历史信号是否随未来行情改变，并衡量它与下一期收益的关系。" : "";
        _autopsyDetailTxt.Text = Current ? "对比扣费后的表现与原始信号，检查交易成本和极端亏损的影响。" : "";
        UpdateActions();
    }

    private static string M(JsonElement item, string field, string format = "0", string suffix = "") =>
        item.GetDouble(field) is double value ? value.ToString(format) + suffix : "—";
    private static bool Off(JsonElement d, string name) => d.TryProp(name, out var flag) && flag.ValueKind == JsonValueKind.False;
    private static bool On(JsonElement d, string name) => MarketChannel.Confirmed(d, name);
    private static string Cause(JsonElement row) => row.GetStr("cause") switch
    {
        "TRUE_NULL_NOISE" => "信号不足", "FRICTION_KILLED" => "成本侵蚀", "REGIME_INVERTED" => "行情切换后反转",
        "TAIL_CROWDED" => "尾部风险集中", _ => "未分类",
    };

    private static string? ArenaVersion(JsonElement d)
    {
        var arena = d.GetObj("arena");
        if (!On(d, "paper_only") || !Off(d, "live_unlock_allowed") || !On(arena, "ok")
            || !Off(arena, "live_execution_enabled") || arena.GetDouble("global_step_id") is not double step || step < 0
            || !arena.TryProp("leaderboard", out var entries) || entries.ValueKind != JsonValueKind.Array) return null;
        var members = arena.GetArr("leaderboard");
        if (members.Count > 3 || members.Any(r => !Off(r, "live_execution_enabled") ||
            r.GetStr("slot_id").Length == 0 || r.GetStr("fingerprint").Length == 0)) return null;
        return step + "|" + string.Join("|", members.Select(r => r.GetStr("slot_id") + "/" + r.GetStr("fingerprint")).Order());
    }

    private void UpdateActions()
    {
        bool ready = Current && !_busy;
        _verify.IsEnabled = _diagnose.IsEnabled = ready && Formula.Length > 0;
        _enroll.IsEnabled = ready && _eligible && !CrossSection && ArenaVersion(_overview) != null;
        _step.IsEnabled = ready && ArenaVersion(_overview) != null && _overview.GetObj("arena").GetArr("leaderboard").Count > 0;
        _enrollHint.Text = !Current ? "已隐匿" : CrossSection ? "截面公式可检验，不能加入单标的模拟" :
            !_eligible && _verdictTxt.Text is not ("待检验" or "计算中") ? "当前结果不满足模拟条件" :
            !_eligible ? "先检验单标的公式，再加入模拟" : !_enroll.IsEnabled ? "等待核对模拟状态" :
            $"单标的模拟  ·  {(Market == "crypto" ? "BTCUSDT" : "SPY")}";
        ToolTip.SetTip(_enroll, CrossSection ? "截面算子需要同时比较多个标的，单标的模拟不适用"
            : "先使用样本库检验公式，再确认单标的模拟范围");
    }

    public async Task RefreshAsync(bool forceNetwork = false)
    {
        if (!Current) { RenderOverview(default); return; }
        int read = ++_read;
        var reply = await _host.Api.GetSwrAsync("/api/research/rigor/overview", TimeSpan.FromMinutes(2),
            forceNetwork: forceNetwork, suppressAuthEvent: true, timeoutSec: 30);
        if (read != _read || !Current) return;
        RenderOverview(reply.Ok && On(reply.Data, "ok") ? reply.Data : default);
    }

    private static string Candidate(JsonElement row)
    {
        string id = row.GetStr("slot_id");
        return id.StartsWith("slot_", StringComparison.Ordinal) ? "候选 " + id[5..] : id;
    }

    private void UpdateSampleSummary() => _sampleSummary.IsVisible =
        _arenaGrid.IsVisible && Bounds.Height >= UiScale.Compact + UiScale.Rail && _sampleSummary.Children.Count > 0;

    private void RenderOverview(JsonElement d)
    {
        _overview = d;
        var gates = d.GetObj("stage6_gates");
        var grave = d.GetObj("graveyard");
        var trials = d.GetObj("evolution");
        var arena = d.GetObj("arena");
        bool valid = On(arena, "ok") && arena.TryProp("leaderboard", out var all) && all.ValueKind == JsonValueKind.Array;
        var rows = valid ? arena.GetArr("leaderboard") : [];
        _kPboGate.Text = gates.GetDouble("cpcv_pbo_max") is double p && gates.GetDouble("dsr_min_prob") is double s
            ? $"PBO≤{p:F2}  DSR≥{s:F2}" : "--";
        _kGraveyard.Text = grave.GetDouble("count") is double n ? $"{n:0} 项   {M(grave, "total_blocked_hits")} 次" : "--";
        _kTrials.Text = trials.GetDouble("effective_trials") is double count ? $"{count:0.#} 次   {M(trials, "total_cycles")} 轮" : "--";
        _kArenaSlots.Text = valid ? $"{rows.Count} / {M(gates, "arena_max_slots")}   z ≥ {M(gates, "arena_min_lw_z", "0.00")}" : "--";
        UpdateCaption();
        _arenaGrid.EmptyText = valid ? "尚未加入模拟候选" : "暂无模拟比较数据";
        _graveGrid.EmptyText = grave.ValueKind == JsonValueKind.Object ? "暂无剔除记录" : "未收到剔除记录";
        _graveGrid.SetRows(grave.GetArr("entries"), r => [r.GetStr("canonical_hash"), Cause(r), r.GetStr("sample_formula"), M(r, "hit_count")]);
        _graveGrid.Height = _graveGrid.HeaderHeight + Math.Clamp(_graveGrid.RowCount, 3, 8) * UiScale.Control;
        var benchmark = arena.GetObj("benchmark");
        int waiting = rows.Count(r => !On(r.GetObj("ledoit_wolf"), "ok"));
        double? minimum = arena.GetObj("thresholds").GetDouble("min_steps");
        if (valid && rows.Count > 0)
            Readings(_sampleSummary, ("模拟轮次", M(arena, "global_step_id")),
                ("有效检验", $"{rows.Count - waiting} / {rows.Count}"),
                ("待补样本", minimum > 0 ? rows.Count(r => !(r.GetDouble("aligned_steps") >= minimum)).ToString() : "—"),
                ("可复核候选", rows.Count(r => On(r.GetObj("ledoit_wolf"), "ok") && On(r, "eligible_for_live_candidate")).ToString()));
        else _sampleSummary.Children.Clear();
        UpdateSampleSummary();
        double? aligned = rows.Count > 0 && rows.All(r => r.GetDouble("aligned_steps") >= 0)
            ? rows.Min(r => r.GetDouble("aligned_steps")) : null;
        _progressTitle.Text = rows.Count > 1 ? "最少对齐期数" : "与基准对齐的样本";
        _sampleCount.Text = aligned == null ? "—" : minimum > 0 ? $"{aligned:0} / {minimum:0} 期" : $"{aligned:0} 期";
        _progress.IsVisible = aligned != null && minimum > 0;
        _progress.Maximum = minimum > 0 ? minimum.Value : 1;
        _progress.Value = Math.Min(aligned ?? 0, _progress.Maximum);
        _comparison.Text = !Current ? "已隐匿" : !valid ? "未取得模拟记录，可刷新重试。" :
            rows.Count == 0 ? "检验单标的公式后，可加入模拟比较。" :
            aligned == null || !(minimum > 0) ? "缺少对齐期数或最低样本要求，暂不判断显著性。" :
            aligned < minimum ? $"还需 {minimum - aligned:0} 期达到最低样本要求。请在有新行情时推进一期。" :
            waiting > 0 ? $"{waiting} 项候选尚无有效检验值，暂不判断显著性。" :
            "请结合检验值和比较门槛，复核候选与等权基准的差异。";
        var bars = new List<MetricBarItem>();
        if (benchmark.GetDouble("forward_return_pct") is double reference)
        {
            foreach (var row in rows)
            {
                if (row.GetDouble("forward_return_pct") is not double value ||
                    row.GetDouble("step_count") is not double steps || steps <= 0 || steps != benchmark.GetDouble("step_count") ||
                    row.GetDouble("aligned_steps") is double matched && matched != steps) continue;
                double diff = value - reference;
                bars.Add(new MetricBarItem(Candidate(row), diff, diff.ToString("+0.00;-0.00;0.00")));
            }
        }
        _returns.SetItems(bars);
        _returns.IsVisible = bars.Count > 1;
        _returns.Height = bars.Count * UiScale.DenseRow + UiScale.Inset;
        _spread.IsVisible = !_returns.IsVisible;
        _spreadTitle.Text = bars.Count == 1 ? $"{bars[0].Label}  ·  相对等权基准（百分点）" : "相对等权基准  ·  收益差（百分点）";
        _spread.Text = bars.Count == 1 ? bars[0].ValueText : "—";
        _spread[!TextBlock.ForegroundProperty] = UiFactory.DynRes(bars.Count == 1 && waiting == 0 ?
            bars[0].Value switch { > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextPrimaryBrush" } : "TextPrimaryBrush");
        if (valid && benchmark.GetDouble("equity_usd") != null) rows.Insert(0, benchmark);
        _arenaGrid.SetRows(rows, r =>
        {
            bool baseline = r.GetStr("slot_id") == "benchmark";
            bool enough = On(r.GetObj("ledoit_wolf"), "ok");
            string status = baseline ? "对照" : !enough ? "样本不足" : On(r, "eligible_for_live_candidate") ? "可复核"
                : Off(r, "eligible_for_live_candidate") ? "观察中" : "待核实";
            return [baseline ? "基准" : Candidate(r), baseline ? "等权持有" : r.GetStr("label_cn", "formula"),
                M(r, "step_count"), M(r, "equity_usd", "N2"), M(r, "forward_return_pct", "+0.00;-0.00;0.00", "%"),
                enough ? M(r, "z_score", "F2") : "—", M(r, "realized_slippage_bps", "F1"), status];
        });
        _arenaGrid.Height = _arenaGrid.HeaderHeight + Math.Max(2, rows.Count) * UiScale.Control;
        UpdateActions();
    }

    private Task RunVerifyFormulaAsync() => AnalyzeAsync(false);
    private Task RunAutopsyAsync() => AnalyzeAsync(true);

    private async Task AnalyzeAsync(bool diagnosis)
    {
        if (!Current || _busy || Formula.Length == 0) return;
        int revision = _revision;
        _busy = true;
        if (!diagnosis) _eligible = false;
        var state = diagnosis ? _diagnosis : _verdictTxt;
        state[!TextBlock.ForegroundProperty] = UiFactory.DynRes("TextSecondaryBrush");
        state.Text = "计算中";
        Readings(diagnosis ? _costs : _signals);
        UpdateActions();
        var target = diagnosis ? _autopsyDetailTxt : _verifyDetailTxt;
        target.Text = "正在计算…";
        try
        {
            string route = diagnosis ? "autopsy" : "verify-formula";
            var reply = await _host.Api.PostAsync($"/api/research/rigor/{route}",
                new { formula = Formula, market = Market, interval = Interval, fee_bps = FeeBps, n_bars = SampleBars, horizon = Horizon });
            if (!Current || revision != _revision) return;
            state[!TextBlock.ForegroundProperty] = UiFactory.DynRes("WarnBrush");
            state.Text = "未完成";
            var data = reply.Data;
            if (!reply.Ok || !On(data, "ok"))
            {
                target.Text = data.GetStr("verdict") == "COMPILE_ERROR" ? "公式编译失败，请检查字段与算子。" : "未取得检验结果，请核对公式和数据源。";
                return;
            }
            string source = data.GetStr("data_source");
            bool timed = source == "warehouse_duckdb" && On(data, "timing_verified") && data.GetDouble("horizon") == 1
                && data.GetDouble("periods_per_year") > 0 && On(data, "diagnostic_only") && Off(data, "live_unlock_allowed");
            string label = source switch
            {
                "warehouse_duckdb" => timed ? "本地样本库，时点已核实" : "本地样本库，时点未核实",
                "deterministic_benchmark" => "合成基准，仅供诊断", _ => "来源未核实",
            };
            var gp = data.GetObj("gp2013_tau");
            var report = diagnosis ? data.GetObj("report") : data;
            if (report.GetStr("formula") != Formula || !diagnosis && (data.GetStr("market") != Market || data.GetStr("interval") != Interval))
            {
                target.Text = "返回的检验对象与当前输入不符，请重新检验。";
                return;
            }
            if (diagnosis)
            {
                state.Text = report.GetDouble("valid_ic_bars") > 0 ? Cause(report) : "样本不足";
                if (report.GetDouble("valid_ic_bars") > 0)
                    Readings(_costs, ("有效观测", M(report, "valid_ic_bars", "0", " 根")),
                        ("方向一致性", M(report, "sign_consistency", "P1")), ("尾损 / 波动", M(report, "cvar_5_std_ratio", "F2")));
                target.Text = $"{label}    前 {M(data, "is_bars_slice")} 根    年化期数 {M(data, "periods_per_year", "0.##")}\n";
                if (report.GetDouble("valid_ic_bars") is not > 0) { target.Text += "有效样本不足"; return; }
                target.Text += $"信息系数  {M(report, "gross_ic_mean", "F4")}      扣费后夏普  {M(report, "net_sharpe_is", "F2")}\n"
                    + $"半衰期  {M(gp, "half_life_bars", "F1")} 期      费用  {M(gp, "fee_bps", "F1")} 基点";
                if (report.GetStr("repair_formula") is { Length: > 0 } formula) target.Text += $"\n建议公式    {formula}";
                return;
            }
            var pre = data.GetObj("prefix_invariance");
            var ort = data.GetObj("orthogonality");
            var deg = data.GetObj("anti_degeneracy");
            string verdict = data.GetStr("verdict");
            bool verified = On(pre, "passed") && Off(data, "graveyard_hit") && (verdict == "WEAK_SIGNAL" || verdict == "PASS" && On(deg, "passed"));
            _eligible = timed && verified && data.GetDouble("bars_evaluated") > 0
                && data.GetArr("symbols").Count >= 4 && !CrossSection;
            _verdictTxt.Text = verdict switch
            {
                "PASS" when verified && timed => "样本检验通过", "WEAK_SIGNAL" when timed => "信号偏弱",
                "DIAGNOSTIC_ONLY" or "PASS" or "WEAK_SIGNAL" => "仅供诊断",
                "GRAVEYARD_HIT" => "已剔除", "LEAKAGE_BLOCKED" => "存在前视偏差", _ => "结论未核实",
            };
            if (verified && timed && verdict == "PASS") state[!TextBlock.ForegroundProperty] = UiFactory.DynRes("GainBrush");
            static string State(JsonElement item) => On(item, "passed") ? "通过" : Off(item, "passed") ? "未通过" : "待核实";
            Readings(_signals, ("检验样本", M(data, "bars_evaluated", "0", " 根")),
                ("前视检查", State(pre)), ("退化检验", State(deg)));
            target.Text = $"{label}    {data.GetArr("symbols").Count} 个标的    年化期数 {M(data, "periods_per_year", "0.##")}\n"
                + $"历史信号最大差异  {M(pre, "max_abs_diff", "0.##E+0")}      平滑周期  {M(gp, "tau_gp")} 期\n"
                + $"信息系数  {M(ort, "gross_ic_mean", "F4")}      稳健 t 值  {M(ort, "gross_hac_t", "F2")}"
                + (CrossSection ? "\n截面算子依赖多个标的，不能用于单标的模拟。" : "");
        }
        finally
        {
            _busy = false;
            UpdateActions();
        }
    }

    private Task RunEnrollArenaAsync() => ChangeArenaAsync(true);
    private Task RunStepArenaAsync() => ChangeArenaAsync(false);

    private async Task ChangeArenaAsync(bool add)
    {
        if (!Current || _busy || !IsEffectivelyVisible || !(add ? _enroll : _step).IsEnabled
            || ArenaVersion(_overview) is not { } before) return;
        int revision = _revision;
        string symbol = Market == "crypto" ? "BTCUSDT" : "SPY";
        var arena = _overview.GetObj("arena");
        string count = M(arena, "global_step_id");
        bool StillCurrent() => Current && IsEffectivelyVisible && revision == _revision;
        _busy = true;
        UpdateActions();
        try
        {
            string message = add ? $"仅模拟 {symbol}   ·   {Interval}   ·   单标的做多\n{Formula}\n"
                + $"{_verdictTxt.Text}。模拟结果与多标的检验口径不同。\n最多保留 3 项，满额时会替换表现最弱的候选。"
                : $"当前已完成 {count} 期。将按同一批报价推进基准与所有候选，并写入模拟账本。";
            if (!await PrismDialog.ShowConfirmAsync(add ? "加入模拟比较" : "推进模拟比较", message + "\n此操作不会发送真实委托。",
                PrismDialogTone.Warning, add ? "确认加入" : "推进一期") || !StillCurrent()) return;
            await RefreshAsync(true);
            if (!StillCurrent()) return;
            if (before != ArenaVersion(_overview))
            {
                _host.Notify("模拟进度或候选已变化，请核对后重新确认", true);
                return;
            }
            var reply = add ? await _host.Api.PostAsync("/api/research/arena/enroll",
                    new { formula = Formula, market = Market, interval = Interval, symbol, label_cn = Formula })
                : await _host.Api.PostAsync("/api/research/arena/step", new { });
            if (!StillCurrent()) return;
            var data = reply.Data;
            string? result = null;
            if (reply.Ok && On(data, "ok") && On(data, "paper_only") && On(data, "shadow_only") && Off(data, "live_unlock_allowed"))
            {
                if (add)
                {
                    var recipe = data.GetObj("slot").GetObj("recipe");
                    if (recipe.GetStr("formula") == Formula && recipe.GetStr("symbol") == symbol
                        && recipe.GetStr("market") == Market && recipe.GetStr("interval") == Interval)
                        result = data.GetStr("action") switch
                        {
                            "enrolled" => "已加入模拟比较", "deduplicated" => "此候选已在比较中",
                            "evicted_and_enrolled" => "已替换最弱候选", _ => null,
                        };
                }
                else if (On(data, "simulation_only") && data.GetStr("data_source") == "warehouse_duckdb"
                    && data.GetDouble("last_step_bar_ts") > 0 && data.GetDouble("global_step_id") == arena.GetDouble("global_step_id") + 1)
                    result = data.GetStr("quote_source") switch
                    {
                        "schwab_live_quotes" when On(data, "source_verified") => "已按嘉信报价推进模拟",
                        "warehouse_last_close" => "已按样本库收盘价模拟一期", _ => null,
                    };
            }
            _host.Notify(result ?? (data.GetStr("code") switch
            {
                "CROSS_SECTION_REQUIRED" => "该公式含截面算子，不能用于单标的模拟",
                "INCOMPATIBLE_ARENA" => "候选的市场和周期需与现有比较组一致",
                "UNVERIFIED_PANEL" => "样本时点或版本未核实，无法推进",
                "INCOMPLETE_QUOTES" => "部分持仓缺少报价，无法推进",
                "DUPLICATE_BAR_TIMESTAMP" => "还没有新的完整行情，未重复推进",
                _ => "未能确认模拟账本结果，请刷新后核对",
            }), result == null);
            await RefreshAsync(true);
        }
        finally
        {
            _busy = false;
            UpdateActions();
        }
    }
}
