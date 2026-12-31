using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed class QuantEngineView : UserControl, IWorkstationView, IDisposable
{
    private sealed record Strategy(JsonElement Data, bool Shadow)
    {
        public string Id => Shadow ? Data.GetStr("slot_id") : Data.GetStr("name", "id");
        public string Label => Data.GetStrOr("label_cn", Id);
        public string Category => Shadow ? "arena" : Data.GetBool("is_custom") ? "custom" : "builtin";
        public string Origin => Category switch { "arena" => "影子", "custom" => "自定义", _ => "内置" };
        public string[] Universe { get; } = Data.GetArr("universe").Where(x => x.ValueKind == JsonValueKind.String)
            .Select(x => x.GetString()!.Trim().ToUpperInvariant()).Where(x => x.Length > 0).Distinct().ToArray();
    }

    private readonly WorkstationHost _host;
    private readonly ExecutionModeButton _live;
    private readonly TextBlock _kUsTitle = Value(), _kUsSub = Note(), _kCrTitle = Value(), _kCrSub = Note();
    private readonly TextBlock _kPmTitle = Value(), _kPmSub = Note(), _kRkTitle = Value(), _kRkSub = Note();
    private readonly TextBlock _inspTitle = Value(), _inspSub = Note(), _scope = Note(), _kind = Note();
    private readonly TextBlock _specNote = new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Classes = { "caption" } };
    private readonly TextBlock _code = new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(12, 8), Classes = { "mono" } };
    private readonly Button _btnActivate = ActionButton("切换模拟策略", "primary");
    private readonly Button _btnOpenChart = ActionButton("查看行情");
    private readonly Button _btnCode = ActionButton("策略说明");
    private readonly TextBox _searchBox = UiFactory.MakeSearch("名称、编号或标的", UiScale.Navigation, UiScale.DenseRow);
    private readonly SkiaMarketGrid _stratGrid = new() { EmptyText = "暂无匹配的策略" };
    private readonly SkiaMarketGrid _posGrid = new() { EmptyText = "暂无持仓记录" };
    private readonly SkiaMarketGrid _auditGrid = new() { EmptyText = "尚未获取风控状态" };
    private readonly LineChartControl _eqChart = new();
    private readonly WorkspaceTabs _tabs;
    private readonly WrapPanel _universe = new();
    private readonly Grid _details = new() { ColumnDefinitions = new ColumnDefinitions("*,*,*"), RowDefinitions = new RowDefinitions("Auto,Auto"), RowSpacing = UiScale.Gap, ColumnSpacing = UiScale.Gap };
    private readonly ScrollViewer _source;
    private readonly ScrollViewer _spec;
    private List<Strategy> _catalog = [];
    private string _filter = "all", _current = "", _mode = "";
    private Strategy? _selected;
    private int _revision, _selection;
    private bool _canChange, _changing;
    private JsonElement _status, _crypto, _prediction;

    private static TextBlock Value() => new() { FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis };
    private static TextBlock Note(string text = "") => new() { Text = text, FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private static Button ActionButton(string text, string style = "ghost") => new() { Content = text, Classes = { style }, FontSize = UiScale.Caption };
    private static StackPanel Actions(params Control[] controls)
    {
        var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
        foreach (var control in controls) row.Children.Add(control);
        return row;
    }

    public QuantEngineView(WorkstationHost host)
    {
        _host = host;
        var top = new Border[] {
            UiFactory.KpiGlassCard("美股策略  ·  当前配置", _kUsTitle, _kUsSub),
            UiFactory.KpiGlassCard("永续合约  ·  模拟净值", _kCrTitle, _kCrSub),
            UiFactory.KpiGlassCard("预测市场  ·  模拟净值", _kPmTitle, _kPmSub),
            UiFactory.KpiGlassCard("美股执行模式", _kRkTitle, _kRkSub) };

        if (FirstRunDetector.LoadPreferences() is { Completed: true, StrategyFilter: "builtin" or "custom" or "arena" } prefs)
            _filter = prefs.StrategyFilter;
        _tabs = new WorkspaceTabs([("all", "全部"), ("current", "已配置"), ("builtin", "内置"), ("custom", "自定义"), ("arena", "影子")], _filter, SelectTab);
        _searchBox.TextChanged += (_, _) => ApplyFilter();
        var reload = ActionButton("重载自定义策略");
        reload.Click += async (_, _) =>
        {
            if (!reload.IsEnabled) return;
            reload.IsEnabled = false;
            try
            {
                var res = await _host.Api.PostAsync("/api/strategies/custom/reload", new { });
                if (res.Ok && res.Data.GetBool("ok")) await RefreshAsync();
                else host.Toast("未确认重载成功，请检查策略文件和服务状态", "warn");
            }
            finally { reload.IsEnabled = true; }
        };
        var refresh = ActionButton("刷新");
        refresh.Click += async (_, _) => await RefreshAsync();
        _stratGrid.SetColumns(new("策略", 0, 3.4f), new("来源", 0, 1.25f), new("标的数", 0, 1, GridColKind.Numeric),
            new("单仓上限", 0, 1.3f, GridColKind.Numeric), new("止损", 0, 1.1f, GridColKind.Numeric), new("状态", 0, 1.35f, GridColKind.Badge));
        _stratGrid.SelectionChanged += row => { if (row is Strategy item) SelectStrategy(item); };
        var library = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(_stratGrid, 1);
        library.Children.Add(_tabs);
        library.Children.Add(_stratGrid);
        var strategies = UiFactory.BentoPane("策略库", Actions(_searchBox, reload, refresh), library);
        _posGrid.SetColumns(new("标的", 0, 1.05f, GridColKind.Symbol), new("数量", 0, 1, GridColKind.Numeric),
            new("均价", 0, 1.2f, GridColKind.Numeric), new("浮盈", 0, 1.3f, GridColKind.Pnl));
        _posGrid.RowDoubleClicked += item => { if (item is string[] row) OpenChart(row[0]); };
        var lower = new Grid { ColumnDefinitions = new ColumnDefinitions("*,1.15*"), ColumnSpacing = UiScale.Gap };
        var holdings = UiFactory.BentoPane("美股持仓", Note("双击打开图表"), _posGrid);
        Grid.SetColumn(holdings, 1);
        lower.Children.Add(UiFactory.BentoPane("账户净值", _scope, _eqChart));
        lower.Children.Add(holdings);
        var left = Stack(strategies, lower);

        _btnActivate.Click += async (_, _) => await ActivateSelectedStrategyAsync();
        _btnOpenChart.Click += (_, _) => { if (_selected?.Universe.FirstOrDefault() is { } symbol) OpenChart(symbol); };
        var research = ActionButton("研究台");
        research.Click += (_, _) => host.Navigate("research");
        _btnCode.Click += async (_, _) => await ShowSourceAsync();
        _spec = new ScrollViewer { Content = new StackPanel
        {
            Margin = new Thickness(13, 9), Spacing = UiScale.Gap,
            Children = { _inspTitle, _inspSub, _details, _specNote, _universe },
        } };
        _source = new ScrollViewer { Content = _code, IsVisible = false };
        var detail = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        var buttons = Actions(_btnActivate, _btnOpenChart, research);
        buttons.Margin = new Thickness(12, 6, 12, 10);
        Grid.SetRow(buttons, 1);
        detail.Children.Add(_spec);
        detail.Children.Add(_source);
        detail.Children.Add(buttons);
        var inspector = UiFactory.BentoPane("策略规格", Actions(_kind, _btnCode), detail);
        _auditGrid.SetColumns(new("检查项", 0, 1.45f), new("状态", 0, 1.15f, GridColKind.Badge), new("依据", 0, 2.65f));
        var drawer = ActionButton("查看日志");
        drawer.Click += (_, _) => host.ToggleEngineDrawer();
        var risk = ActionButton("进入风控");
        risk.Click += (_, _) => host.Navigate("risk");
        _live = new ExecutionModeButton(host);
        var right = Stack(inspector, UiFactory.BentoPane("运行核对", Actions(_live, drawer, risk), _auditGrid));
        var body = new Grid { ColumnDefinitions = { UiFactory.ColStar(1.42, 565), UiFactory.ColFixed(8), UiFactory.ColStar(1, 382) } };
        var split = UiFactory.BentoSplitCol();
        Grid.SetColumn(split, 1);
        Grid.SetColumn(right, 2);
        body.Children.Add(left);
        body.Children.Add(split);
        body.Children.Add(right);
        Content = UiFactory.MonitorLayout(body, top);
        host.PrivacyMaskChanged += OnPrivacyChanged;
        host.AccountChanged += OnAccountChanged;
        DetachedFromVisualTree += (_, _) => { _selection++; CloseSource(); };
        Reset();
    }

    private static Grid Stack(Control upper, Control lower)
    {
        var divider = UiFactory.BentoSplitRow();
        Grid.SetRow(divider, 1);
        Grid.SetRow(lower, 2);
        return new Grid { RowDefinitions = { UiFactory.RowStar(1.4, 202), UiFactory.RowFixed(8), UiFactory.RowStar(1, 164) },
            Children = { upper, divider, lower } };
    }

    public void ApplyTheme(bool light, bool glass)
    {
        _eqChart.IsLightTheme = light;
        _eqChart.IsGlassBackdrop = glass;
    }

    private void Reset()
    {
        _canChange = false;
        _mode = _current = "";
        _live.Update(default);
        _status = _crypto = _prediction = default;
        _auditGrid.Clear();
        _catalog.Clear();
        ApplyFilter();
        RenderAccounts();
    }

    public async Task RefreshAsync(bool silent = false)
    {
        int revision = ++_revision;
        var scope = _host.Accounts;
        Task<ApiResult> Read(string path, int age = 8) =>
            _host.Api.GetSwrAsync(path, TimeSpan.FromSeconds(age), !silent, suppressAuthEvent: true, timeoutSec: 10);
        var results = await Task.WhenAll(Read(scope.StatusUrl(), 4), Read("/api/settings"), Read("/api/strategies", 30),
            Read("/api/research/arena/status", 15), Read(scope.CryptoUrl), Read("/api/prediction/overview", 20),
            Read(scope.RiskUrl), Read("/api/reconcile/status", 20));
        if (revision != _revision || scope != _host.Accounts) return;
        JsonElement ReadData(int n) => results[n].Ok && results[n].Data.GetBool("ok", true) ? results[n].Data : default;
        _status = scope.MatchesStatus(ReadData(0)) ? ReadData(0) : default;
        _crypto = scope.MatchesCrypto(ReadData(4)) ? ReadData(4).GetObj("alpha_x") : default;
        _prediction = ReadData(5).GetObj("ledger", "paper_ledger");
        var cfg = ReadData(1).GetObj("config");
        _live.Update(cfg);
        var overall = scope.MatchesRisk(ReadData(6)) ? ReadData(6).GetObj("overall") : default;
        var arena = ReadData(3);
        _mode = AccountScope.StockMode(_status);
        _current = MarketChannel.Normalize(cfg.GetStr("venue")) == scope.Stock ? cfg.GetStr("strategy_mode") : "";
        _canChange = CanChange(scope, _status, cfg) && !overall.GetBool("kill_switch");
        _catalog = ReadData(2).GetArr("strategies").Select(s => new Strategy(s, false))
            .Concat(arena.GetArr("leaderboard", "entries").Select(s => new Strategy(s, true)))
            .Where(s => s.Id.Length > 0).DistinctBy(s => (s.Shadow, s.Id)).OrderByDescending(Current).ToList();
        ApplyFilter();
        RenderAccounts();

        bool halted = ReadData(0).GetBool("kill_switch") || overall.GetBool("kill_switch");
        string stop = halted ? "已急停" : _status.TryProp("kill_switch", out var state) && state.ValueKind == JsonValueKind.False ? "未触发" : "待核实";
        string risk = overall.GetStr("level") switch { "critical" => "高风险", "warn" => "预警", "ok" => "正常", _ => "待同步" };
        var reconciliation = ReadData(7).GetArr("rows").FirstOrDefault(row =>
            MarketChannel.Normalize(row.GetStr("venue")) == scope.Stock && row.GetStr("domain") ==
                (_mode == "paper" ? "US Equities (Paper)" : "US Equities (Live)"));
        bool both = reconciliation.GetDouble("local_nav_usd").HasValue && reconciliation.GetDouble("venue_nav_usd").HasValue;
        string result = reconciliation.GetStr("status") switch
        {
            "MATCHED" when both => "一致", "DRIFT" when both => "有差异", "UNVERIFIED" => "未核实", _ => "待同步",
        };
        bool arenaKnown = arena.TryProp("leaderboard", out _) || arena.TryProp("entries", out _);
        _auditGrid.SetRows(new string[][]
        {
            ["急停开关", stop, "仅表示急停开关状态"],
            ["账户风控", risk, overall.GetDouble("score") is double score ? $"风险评分  {score:0.##}" : "暂无完整风险评分"],
            ["美股对账", _mode.Length == 0 ? "待同步" : result, both ? "本地与渠道快照" : "缺少独立比对记录"],
            ["策略配置", _canChange ? "可切换" : "只读", _canChange ? "模拟盘需人工确认" : "请核实账户及模式"],
            ["影子候选", arenaKnown ? $"{_catalog.Count(x => x.Shadow)} 项" : "待同步", "晋升须在研究台复核"],
        }, row => row);
    }

    private static bool CanChange(AccountScope scope, JsonElement status, JsonElement config) =>
        scope.MatchesStatus(status) && AccountScope.StockMode(status) == "paper" &&
        status.TryProp("kill_switch", out var stop) && stop.ValueKind == JsonValueKind.False &&
        MarketChannel.Normalize(status.GetObj("system").GetStr("venue")) == scope.Stock &&
        MarketChannel.Normalize(config.GetStr("venue")) == scope.Stock && config.GetStr("execution_mode") == "paper" &&
        !config.GetBool("live_auto_trade_enabled") && config.GetStr("strategy_mode").Length > 0;

    private void RenderAccounts()
    {
        var accounts = _host.Accounts;
        var source = new MarketChannel("tradfi", accounts.Stock, "equity", true).Name;
        var crypto = new MarketChannel("crypto", accounts.Crypto, "perpetual", true).Name;
        bool hidden = _host.PrivacyMasked;
        string Amount(double? value) => value is double x ? _host.MaskAmount(JsonExt.FmtUsd(x)) : "—";
        var ledger = _mode switch { "live" => _status.GetObj("live_ledger"), "paper" => _status.GetObj("paper_ledger"), _ => default };
        var state = _mode == "paper" ? _status.GetObj("status") : default;
        _scope.Text = source + (_mode switch { "live" => "  ·  实盘", "paper" => "  ·  模拟", _ => "  ·  待核实" });
        _kUsTitle.Text = _catalog.FirstOrDefault(Current)?.Label ?? (_current.Length > 0 ? _current : "—");
        ToolTip.SetTip(_kUsTitle, _kUsTitle.Text);
        _kUsSub.Text = $"{source}  ·  净值  {Amount(state.GetDouble("equity") ?? ledger.GetDouble("equity", "equity_usd"))}";
        _kCrTitle.Text = Amount(_crypto.GetDouble("equity_usd"));
        _kCrSub.Text = _crypto.GetDouble("current_drawdown_pct") is double dd ?
            $"{crypto}  ·  回撤  {_host.MaskAmount($"{dd:F2}%")}" : $"{crypto}  ·  缺少回撤记录";
        _kPmTitle.Text = Amount(_prediction.GetDouble("equity_usd", "equity"));
        _kPmSub.Text = _prediction.GetDouble("brier_score") is double brier ? $"布赖尔评分  {brier:F4}" : "暂无已校准评分";
        _kRkTitle.Text = _mode switch { "paper" => "模拟盘", "live" => "实盘", _ => "待核实" };
        _kRkSub.Text = _status.GetBool("kill_switch") ? "急停已触发" : $"策略 {_catalog.Count(s => !s.Shadow)} 项  ·  影子 {_catalog.Count(s => s.Shadow)} 项";

        _posGrid.EmptyText = hidden ? "已隐匿持仓" : "暂无可用持仓";
        _eqChart.EmptyText = hidden ? "已隐匿账户曲线" : "暂无账户净值";
        _posGrid.Clear();
        _eqChart.SetData([]);
        if (hidden || _mode.Length == 0) return;
        if (!state.TryProp("positions", out var holdings)) ledger.TryProp("positions", out holdings);
        IEnumerable<(string Symbol, JsonElement Data)> rows = holdings.ValueKind switch
        {
            JsonValueKind.Object => holdings.EnumerateObject().Select(p => (p.Name, p.Value)),
            JsonValueKind.Array => holdings.EnumerateArray().Select(p => (p.GetStr("symbol", "ticker"), p)),
            _ => [],
        };
        var positions = new List<string[]>();
        foreach (var (symbol, row) in rows)
        {
            var qty = row.GetDouble("qty", "shares", "quantity") ?? (row.ValueKind == JsonValueKind.Number ? row.GetDouble() : null);
            if (symbol.Length == 0 || qty is null or 0 || !double.IsFinite(qty.Value)) continue;
            double? avg = row.GetDouble("avg_price", "entry_price", "average_price");
            double? pnl = row.GetDouble("unrealized_pnl_usd", "unrealized_pnl", "pnl");
            positions.Add([symbol, qty.Value.ToString("0.####"), avg?.ToString("N2") ?? "—", pnl?.ToString("+0.00;-0.00;0.00") ?? "—"]);
        }
        _posGrid.SetRows(positions, x => x);
        var series = _mode == "paper" ? _status.GetObj("curves").GetArr("paper_equity") : [];
        if (series.Count < 2)
        {
            var history = ledger.GetArr("equity_curve", "daily_equity_series");
            if (history.Count > series.Count) series = history;
        }
        if (series.Count == 0) series = state.GetArr("equity_curve", "daily_equity_series");
        var daily = ledger.GetObj("daily_equity");
        if (daily.ValueKind != JsonValueKind.Object) daily = state.GetObj("daily_equity");
        var points = series.Select(p => (Date: p.GetStr("ts", "date", "time", "t"), Value: p)).ToList();
        if (points.Count < 2 && daily.ValueKind == JsonValueKind.Object && daily.EnumerateObject().Count() > points.Count)
        {
            points.Clear();
            points.AddRange(daily.EnumerateObject().OrderBy(p => p.Name).Select(p => (p.Name, p.Value)));
        }
        var values = points.Select(p => p.Value.ValueKind == JsonValueKind.Number ? p.Value.GetDouble()
            : p.Value.GetDouble("last_equity", "equity", "equity_usd", "value", "start_equity") ?? double.NaN).ToArray();
        var latest = state.GetDouble("equity") ?? ledger.GetDouble("equity", "equity_usd") ?? values.LastOrDefault(double.IsFinite, double.NaN);
        if (double.IsFinite(latest))
        {
            _kUsSub.Text = $"{source}  ·  净值  {Amount(latest)}";
            _eqChart.EmptyText = $"账户净值  {Amount(latest)}";
        }
        if (values.Count(double.IsFinite) >= 2)
            _eqChart.SetData([new ChartSeries("净值", Color.Parse("#438CFF"), values, true)],
                points.Select(p => p.Date.Length >= 10 && p.Date[4] == '-' ? p.Date[5..10] : p.Date).ToList(), prefix: "$");
    }

    private bool Current(Strategy item) => !item.Shadow && item.Id == _current;
    private static string Ratio(JsonElement row, string key) => row.GetDouble(key) is double p ? $"{p * 100:0.##}%" : "—";

    internal void OpenArena()
    {
        _searchBox.Text = "";
        SelectTab("arena");
    }

    private void SelectTab(string key)
    {
        _filter = key;
        _tabs.Select(key);
        ApplyFilter();
    }

    private void ApplyFilter()
    {
        string query = _searchBox.Text?.Trim() ?? "";
        var rows = _catalog.Where(s => (_filter == "all" || s.Category == _filter || _filter == "current" && Current(s)) &&
            (s.Label.Contains(query, StringComparison.OrdinalIgnoreCase) || s.Id.Contains(query, StringComparison.OrdinalIgnoreCase)
                || s.Universe.Any(x => x.Contains(query, StringComparison.OrdinalIgnoreCase)))).ToList();
        bool compare = _filter == "arena" && _host.OwnerWindow is MainWindow { Options.ShadowComparison: true };
        if (compare)
        {
            _stratGrid.SetColumnHeaders("策略", "来源", "步数", "前向收益", "最大回撤", "状态");
            _stratGrid.SetRows(rows, s => [s.Label, s.Origin, s.Data.GetStrOr("step_count", "—"),
                s.Data.GetDouble("forward_return_pct") is double ret ? $"{ret:+0.00;-0.00;0.00}%" : "—",
                s.Data.GetDouble("max_drawdown_pct") is double dd ? $"{dd:0.00}%" : "—", "观察中"]);
        }
        else
        {
            _stratGrid.SetColumnHeaders("策略", "来源", "标的数", "单仓上限", "止损", "状态");
            _stratGrid.SetRows(rows, s => [s.Label, s.Origin, s.Universe.Length > 0 ? s.Universe.Length.ToString() : "—",
                Ratio(s.Data, "max_position_pct"), Ratio(s.Data, "intraday_stop_loss_pct"),
                Current(s) ? "已配置" : s.Shadow ? "观察中" : s.Data.GetBool("paper_only") ? "仅模拟" : "可研究"]);
        }
        var selected = rows.FirstOrDefault(s => s.Id == _selected?.Id && s.Category == _selected.Category) ?? rows.FirstOrDefault();
        SelectStrategy(selected);
    }

    private void SelectStrategy(Strategy? strategy)
    {
        bool same = strategy?.Id == _selected?.Id && strategy?.Category == _selected?.Category &&
            strategy?.Data.GetRawText() == _selected?.Data.GetRawText();
        _selected = strategy;
        _stratGrid.Highlight(strategy);
        UpdateActions();
        if (same && strategy != null) return;
        _selection++;
        CloseSource();
        _spec.Offset = default;
        _details.Children.Clear();
        _universe.Children.Clear();
        _inspTitle.TextWrapping = TextWrapping.Wrap;
        _inspTitle.Text = strategy?.Label ?? "暂无可选策略";
        ToolTip.SetTip(_inspTitle, strategy?.Label);
        _kind.Text = strategy?.Origin ?? "";
        _inspSub.Text = strategy?.Id ?? "";
        _specNote.Text = strategy == null ? "可切换筛选范围，或刷新策略库。" : "";
        if (strategy == null) return;
        var s = strategy.Data;
        void Metric(string name, string text)
        {
            var label = Value();
            label.FontSize = UiScale.Label;
            label.Text = text;
            ToolTip.SetTip(label, text);
            var metric = new StackPanel { Spacing = UiScale.Unit, Children = { Note(name), label } };
            Grid.SetRow(metric, _details.Children.Count / 3);
            Grid.SetColumn(metric, _details.Children.Count % 3);
            _details.Children.Add(metric);
        }
        if (strategy.Shadow)
        {
            Metric("前向收益", s.GetDouble("forward_return_pct") is double ret ? $"{ret:+0.00;-0.00;0.00}%" : "—");
            Metric("最大回撤", s.GetDouble("max_drawdown_pct") is double dd ? $"{dd:0.00}%" : "—");
            Metric("样本步数", s.GetStrOr("step_count", "—"));
            Metric("检验统计量", s.GetObj("ledoit_wolf").GetBool("ok") ? s.GetDouble("z_score")?.ToString("F3") ?? "—" : "—");
            Metric("实际滑点", s.GetDouble("realized_slippage_bps") is double slip ? $"{slip:0.00} bp" : "—");
            Metric("进入候选", s.GetBool("eligible_for_live_candidate") ? "符合条件" : "待核实");
            _specNote.Text = "影子记录仅用于观察。请在研究台核实样本与晋升条件。";
            return;
        }
        Metric("持仓上限", s.GetStrOr("max_positions", "—"));
        Metric("单仓上限", Ratio(s, "max_position_pct"));
        Metric("日内止损", Ratio(s, "intraday_stop_loss_pct"));
        Metric("回看天数", s.GetStrOr("history_days", "—"));
        Metric("防御标的", s.GetStrOr("defensive_symbol", "—"));
        Metric("资产类型", s.GetStr("asset_kind") switch
        {
            "etf_basket" => "基金组合", "equities" or "stock" or "stocks" => "股票", "crypto" => "加密资产",
            var kind => kind.Length > 0 ? kind : "—",
        });
        _specNote.Text = strategy.Universe.Length > 0 ? $"标的池  ·  {strategy.Universe.Length} 只" : "未提供固定标的池";
        foreach (string symbol in strategy.Universe)
        {
            var button = ActionButton(symbol);
            button.Margin = new Thickness(0, 0, 4, 4);
            button.Padding = new Thickness(8, 3);
            button.Click += (_, _) => OpenChart(symbol);
            _universe.Children.Add(button);
        }
    }

    private void OpenChart(string symbol)
    {
        string market = symbol.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi";
        _host.Navigate("terminal");
        _host.LinkBroker.PublishSymbol(LinkGroup.Blue, market, symbol.ToUpperInvariant(), "quant_engine");
    }

    private void UpdateActions()
    {
        bool current = _selected != null && Current(_selected);
        _btnActivate.IsEnabled = !_changing && _canChange && !current && _selected is { Shadow: false };
        _btnActivate.Content = current ? "当前已配置" : "切换模拟策略";
        _btnOpenChart.IsEnabled = _selected?.Universe.Length > 0;
        _btnCode.IsEnabled = _selected != null && !_host.PrivacyMasked;
    }

    private void CloseSource()
    {
        _source.IsVisible = false;
        _spec.IsVisible = true;
        _code.Text = "";
        _btnCode.Content = _selected?.Category == "custom" ? "查看源码" : "策略说明";
        UpdateActions();
    }

    private async Task ShowSourceAsync()
    {
        if (_source.IsVisible) { CloseSource(); return; }
        if (_selected is not { } strategy || _host.PrivacyMasked) return;
        _btnCode.Content = "返回规格";
        _spec.IsVisible = false;
        _source.IsVisible = true;
        _source.Offset = default;
        if (strategy.Category != "custom")
        {
            var row = strategy.Data;
            string info = strategy.Shadow ? "影子测算，不可直接设为执行策略" : row.GetBool("validated") ? "通过策略库验证" : "未提供通过记录";
            _code.Text = $"{strategy.Label}\n{strategy.Id}\n\n{info}\n{row.GetStr("research_id", "strategy_type")}\n\n{row.GetStrOr("summary", _specNote.Text ?? "")}";
            return;
        }
        _code.Text = "正在读取策略源码…";
        int selection = _selection;
        string code = await StrategyCatalog.SourceAsync(_host, strategy.Id);
        if (selection != _selection || !_source.IsVisible || _host.PrivacyMasked) return;
        _code.Text = code.Length > 0 ? code : "未读取到当前策略的源码";
    }

    private async Task ActivateSelectedStrategyAsync()
    {
        if (_changing || !_btnActivate.IsEnabled || _selected is not { Shadow: false } target) return;
        var scope = _host.Accounts;
        var previous = _current;
        int selection = _selection;
        bool Unchanged() => selection == _selection && scope == _host.Accounts && _current == previous && _canChange && IsEffectivelyVisible;
        _changing = true;
        UpdateActions();
        try
        {
            await SwitchPaperAsync(_host, previous, target.Label, target.Id, target.Data, Unchanged);
            await RefreshAsync();
        }
        finally { _changing = false; UpdateActions(); }
    }

    internal static async Task SwitchPaperAsync(WorkstationHost host, string previous, string label, string id,
        JsonElement data, Func<bool> unchanged)
    {
        var scope = host.Accounts;
        if (!await PrismDialog.ShowConfirmAsync("切换美股模拟策略",
            $"{scope.Stock.ToUpperInvariant()}  ·  模拟盘\n当前配置  {previous}\n目标策略  {label}  ({id})\n\n将修改后续模拟任务使用的策略。已有持仓不会自动清空。",
            PrismDialogTone.Warning, "确认切换")) return;
        var responses = await Task.WhenAll(host.Api.GetAsync(scope.StatusUrl(), true, 8), host.Api.GetAsync("/api/settings", true, 8),
            host.Api.GetAsync("/api/strategies", true, 8));
        var config = responses[1].Data.GetObj("config");
        if (!unchanged() || !responses.All(r => r.Ok) || !CanChange(scope, responses[0].Data, config) ||
            config.GetStr("strategy_mode") != previous || !responses[2].Data.GetArr("strategies").Any(s => s.GetStr("name", "id") == id &&
                (data.ValueKind == JsonValueKind.Undefined || s.GetRawText() == data.GetRawText())))
        {
            host.Toast("账户、模式或策略已变化，请核实后重新确认", "warn");
            return;
        }
        var response = await host.Api.PostAsync("/api/settings", new
        {
            config = new { strategy_mode = id },
            expected = new { venue = scope.Stock, execution_mode = "paper", strategy_mode = previous },
        });
        var saved = response.Data.GetObj("settings").GetObj("config");
        bool verified = response.Ok && response.Data.GetBool("ok") && saved.GetStr("strategy_mode") == id &&
            saved.GetStr("execution_mode") == "paper" && MarketChannel.Normalize(saved.GetStr("venue")) == scope.Stock;
        host.Toast(verified ? $"模拟策略已配置为 {label}" : response.StatusCode == 409 ?
            "设置已被其他窗口修改，本次未切换" : "未确认切换成功，请核实最新配置", verified ? "ok" : "warn");
    }

    private void OnPrivacyChanged(bool masked)
    { if (masked) CloseSource(); RenderAccounts(); }

    private void OnAccountChanged()
    {
        _revision++;
        Reset();
        if (IsEffectivelyVisible) _ = RefreshAsync();
    }

    public void Dispose()
    {
        _revision++;
        _selection++;
        CloseSource();
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
        _host.AccountChanged -= OnAccountChanged;
    }
}
