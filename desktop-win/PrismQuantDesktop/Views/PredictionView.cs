using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class PredictionView : UserControl, IWorkstationView, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly WorkspaceTabs _tabs, _filters;
    private readonly Dictionary<string, Control> _panels;
    private readonly ContentControl _pane = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch };
    private readonly TextBlock _kEqVal = Value(), _kEqSub = Note(), _kBrierVal = Value(), _kBrierSub = Note();
    private readonly TextBlock _kSigVal = Value(), _kSigSub = Note(), _kGateVal = Value(), _kGateSub = Note(), _badgeClob = Note();
    private readonly TextBlock _title = new() { FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _context = Note(), _scanTime = Note(), _prob = Value(), _model = Value(), _edge = Note();
    private readonly TextBlock _advice = new() { FontSize = UiScale.Caption, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _orderNote = new() { FontSize = UiScale.Caption, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap };
    private readonly ProgressBar _marketBar = Bar("#3389F5"), _modelBar = Bar("#9D7BEF");
    private readonly Button _btnAutoToggle = Action("自动模式待同步"), _best = Action("定位最高净优势");
    private readonly Button _liveGate = Action("实盘准入", "seg");
    private readonly Button _chooseYes = Action("模拟买「是」", "seg"), _chooseNo = Action("模拟买「否」", "seg");
    private readonly Button _yes = Action("确认模拟买「是」", "success"), _no = Action("确认模拟买「否」", "danger");
    private readonly Button _preview = Action("预演买「是」"), _quoteOrder = Action("获取最新盘口", "primary");
    private readonly TextBlock _budget = Note(), _estimate = Note();
    private string _entrySide = "YES";
    private readonly Button _btnCloseEarly = Action("模拟平仓"), _basket = Action("模拟建仓"), _archive = Action("归档并新建"), _reset = Action("重置");
    private readonly TextBox _txtSearch = UiFactory.MakeSearch("事件、品种或编号", 194);
    private readonly TextBox _stake = UiFactory.MakeInput("美元", mono: true);
    private readonly TextBox _basketStake = UiFactory.MakeInput("美元", 80, mono: true);
    private readonly SkiaMarketGrid _eventGrid = new() { EmptyText = "暂无对应事件，可调整筛选或重新扫描" };
    private readonly SkiaMarketGrid _gridOpen = new() { EmptyText = "暂无模拟持仓" }, _gridSettled = new() { EmptyText = "暂无已结算事件" };
    private readonly SkiaMarketGrid _gridArb = new() { EmptyText = "暂无组合记录" }, _gridGate = new() { EmptyText = "暂无准入报告" };
    private readonly SkiaMarketGrid _parameters = new() { EmptyText = "暂无策略参数" };
    private readonly LineChartControl _ledgerPnlChart = new() { EmptyText = "至少需要两笔有效结算记录" };
    private readonly LineChartControl _brierCurveChart = new() { EmptyText = "暂无完整的配对校准样本" };
    private readonly SkiaMetricBars _pillarBars = new() { PrimaryLegend = "活跃持仓数", EmptyText = "暂无策略持仓统计" };
    private readonly TextBlock _iv = Note(), _arbNote = Note(), _ledgerStats = Note(), _gateSummary = Note();
    private readonly ScrollViewer _detail = new();
    private readonly DispatcherTimer _freshness = new() { Interval = TimeSpan.FromMilliseconds(500) };
    private string _activeTab = "events", _filter = "all";
    private JsonElement _data, _route, _position, _opportunity;
    private JsonElement Config => _data.GetObj("config");
    private JsonElement Ledger => _data.GetObj("ledger");
    private List<PredictionEvent> _events = [];
    private PredictionEvent? _selected;
    private int _revision, _contextVersion;
    private bool _busy;

    private static TextBlock Value() => new() { FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis, Classes = { "mono" } };
    private static TextBlock Note(string text = "") => new() { Text = text, FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private static ProgressBar Bar(string hex) => new() { Minimum = 0, Maximum = 1, Height = 6, Foreground = new SolidColorBrush(Color.Parse(hex)) };
    private static Button Action(string text, string style = "ghost") => new() { Content = text, Classes = { style }, FontSize = UiScale.Caption };
    private static Button Run(string text, Func<Task> action)
    {
        var button = Action(text);
        button.Click += async (_, _) => await action();
        return button;
    }

    private static StackPanel Row(params Control[] items)
    {
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        foreach (var item in items) panel.Children.Add(item);
        return panel;
    }

    private static Grid Columns(Control left, Control right, double ratio = 1.55, double minRight = 349)
    {
        var split = UiFactory.BentoSplitCol();
        Grid.SetColumn(split, 1);
        Grid.SetColumn(right, 2);
        return new Grid { ColumnDefinitions = { UiFactory.ColStar(ratio, 510), UiFactory.ColFixed(8), UiFactory.ColStar(1, minRight) }, Children = { left, split, right } };
    }

    private static Grid Vertical(Control above, Control below, string rows = "Auto,*", int gap = 8)
    {
        Grid.SetRow(below, 1);
        return new Grid { RowDefinitions = new RowDefinitions(rows), RowSpacing = gap, Children = { above, below } };
    }

    public PredictionView(WorkstationHost host)
    {
        _host = host;
        _third = new ThirdPaperPanel(host) { IsVisible = false };
        _tabs = new WorkspaceTabs([("events", "事件定价"), ("ledger", "模拟账本"), ("pillars", "策略与组合"), ("gate", "校准与准入"), ("third", "V3 模拟盘")], _activeTab, SwitchTab);
        _filters = new WorkspaceTabs([("all", "全部事件"), ("edge", "正净优势"), ("options", "期权定价")], _filter, SelectFilter);
        var settings = Action("预测设置");
        settings.Click += (_, _) => host.NavigateToSettingsSection("prediction");
        _btnAutoToggle.Click += async (_, _) => await ToggleAutoAsync();
        var dot = _probeDot;
        var latency = _probeLabel;
        var probe = Action("交易所接口");
        probe.Content = Row(dot, latency);
        bool probing = false;
        async Task Measure()
        {
            if (probing || !host.PublicStreamsEnabled || _usingBinance) return;
            probing = true;
            try
            {
                long ms = await HomeView.MeasureVenueAsync("polymarket");
                if (host.PublicStreamsEnabled && !_usingBinance)
                    HomeView.DisplayLatency(dot, latency, ms, true);
            }
            finally { probing = false; }
        }
        probe.Click += async (_, _) =>
        {
            if (_usingBinance) await RefreshDepth();
            else await Measure();
        };
        HomeView.WatchLatency(probe, () => host.PublicStreamsEnabled, Measure);
        var venue = new MarketChannelPicker(host);
        _venueButton = venue;
        var actions = _venueTools = Row(venue, probe, _badgeClob, _btnAutoToggle, settings);
        SizeChanged += (_, _) => _badgeClob.IsVisible = Bounds.Width >= UiScale.Wide + UiScale.Navigation && !_usingBinance;
        _contractFilters = new WorkspaceTabs([("all", "全部事件"), ("direction", "涨跌"), ("binary", "是非"), ("held", "持仓")], "all", SelectContractFilter);
        _contractTabs = new WorkspaceTabs([("events", "事件定价"), ("ledger", "模拟账本"), ("third", "V3 模拟盘")], "events", SelectContractTab) { IsVisible = false };
        var strip = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap, Children = { _tabs, _contractTabs, actions } };
        Grid.SetColumn(actions, 1);
        var numbers = new Border[] {
            UiFactory.KpiGlassCard("模拟账户净值", _kEqVal, _kEqSub),
            UiFactory.KpiGlassCard("布赖尔评分", _kBrierVal, _kBrierSub),
            UiFactory.KpiGlassCard("扫描事件", _kSigVal, _kSigSub),
            UiFactory.KpiGlassCard("实盘准入", _kGateVal, _kGateSub) };
        ToolTip.SetTip(_kBrierVal, LocaleService.Tr("布赖尔评分  ·  越低越好"));
        _panels = new() { ["events"] = BuildEvents(), ["ledger"] = BuildLedger(), ["pillars"] = BuildPillars(), ["gate"] = BuildGate() };
        var normal = UiFactory.MonitorLayout(_pane, numbers);
        _normal = normal;
        _binance = BinancePanel();
        _binance.IsVisible = false;
        Content = Vertical(UiFactory.CommandBar(strip), new Grid { Children = { normal, _binance, _third } });
        _freshness.Tick += (_, _) =>
        {
            if (_usingBinance && _otherDepth.ValueKind == JsonValueKind.Object && !ValidDepth(_otherDepth))
            {
                _otherDepth = default;
                WriteDepth(!_isUp, default);
            }
            if (_usingBinance && _depth.ValueKind == JsonValueKind.Object && !ValidDepth(_depth))
                ResetDepth("盘口已过期，等待新报价");
            UpdateActions();
        };
        AttachedToVisualTree += (_, _) =>
        {
            var sources = _sources = PredictionSources.Read();
            _binancePaper = sources.Paper;
            _venueOverride = null;
            SelectVenue(sources.Binance);
        };
        DetachedFromVisualTree += (_, _) => { _listVersion++; _venueVersion++; _pairVersion++; ResetAccess(); _freshness.Stop(); _contextVersion++; _revision++; };
        host.PrivacyMaskChanged += OnPrivacyChanged;
        SwitchTab(_activeTab);
        Render();
    }

    private Control BuildEvents()
    {
        var scan = Run("扫描事件", () => ScanAsync(false));
        var review = Run("模型复核", () => ScanAsync(true));
        _best.Click += (_, _) =>
        {
            if (_topEvent is not { } best) return;
            _txtSearch.Text = best.Id;
            SelectFilter("all");
            SelectEvent(best);
        };
        _txtSearch.TextChanged += (_, _) => ApplyFilter();
        _eventGrid.SetColumns(new("预测事件", 0, 3.55f), new("市场概率", 0, 1.08f, GridColKind.Numeric),
            new("模型概率", 0, 1.08f, GridColKind.Numeric), new("净优势", 0, 1.1f, GridColKind.Pnl), new("信号", 0, .8f, GridColKind.Badge));
        _eventGrid.SelectionChanged += item => { if (item is PredictionEvent ev) SelectEvent(ev); };
        var left = Observation(Row(_best, scan, review), _filters, _txtSearch, _eventGrid, _scanTime, _iv);
        Control ProbabilityRow(string title, TextBlock value, ProgressBar bar)
        {
            var caption = Note(title);
            caption.TextWrapping = TextWrapping.Wrap;
            caption.TextTrimming = TextTrimming.None;
            var label = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit,
                Children = { caption, value } };
            Grid.SetColumn(value, 1);
            bar.MinWidth = 0;
            return Vertical(label, bar, "Auto,Auto", UiScale.Unit);
        }
        var probabilities = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Section };
        var market = ProbabilityRow("市场 · 是", _prob, _marketBar);
        var model = ProbabilityRow("模型 · 是", _model, _modelBar);
        Grid.SetColumn(model, 1);
        probabilities.Children.Add(market);
        probabilities.Children.Add(model);
        var details = new StackPanel
        {
            Margin = UiScale.PanelPadding, Spacing = UiScale.Inset,
            Children = { _context, _title, BookTable(_yesBook, _noBook) },
        };
        _refreshEntry.Click += async (_, _) => await RefreshBookAsync(false);
        _stake.PropertyChanged += (_, e) => { if (e.Property == TextBox.TextProperty) { _contextVersion++; UpdateActions(); } };
        _liveGate.Click += (_, _) => SwitchTab("gate");
        ToolTip.SetTip(_liveGate, "查看预测实盘授权，手动订单仅限模拟");
        _chooseYes.Classes.Add("buy-yes");
        _chooseNo.Classes.Add("buy-no");
        _chooseYes.Click += async (_, _) => await ChooseSideAsync("YES");
        _chooseNo.Click += async (_, _) => await ChooseSideAsync("NO");
        _quoteOrder.Click += async (_, _) => await RefreshBookAsync(false);
        _yes.Click += async (_, _) => await PaperAsync("YES");
        _no.Click += async (_, _) => await PaperAsync("NO");
        _preview.Click += async (_, _) => await PreviewAsync();
        var sides = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Gap,
            Children = { _chooseYes, _chooseNo } };
        Grid.SetColumn(_chooseNo, 1);
        foreach (var button in new[] { _chooseYes, _chooseNo, _yes, _no, _quoteOrder })
        {
            button.HorizontalAlignment = HorizontalAlignment.Stretch;
            button.MinHeight = UiScale.Field;
            button.FontSize = UiScale.Label;
        }
        var directions = new Border { CornerRadius = UiScale.Medium, Padding = UiScale.CompactPadding, Child = sides };
        directions[!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceFieldBrush");
        _stake.MaxWidth = UiScale.BrandIcon + UiScale.Large;
        var amounts = new Grid { HorizontalAlignment = HorizontalAlignment.Left,
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto,Auto"), ColumnSpacing = UiScale.Gap,
            Children = { Note("金额 · 美元"), _stake } };
        Grid.SetColumn(_stake, 1);
        foreach (int value in new[] { 1, 5, 10 })
        {
            var preset = Action("$" + value, "seg");
            preset.MinHeight = UiScale.Control;
            preset.Click += (_, _) => _stake.Text = value.ToString("0.00", CultureInfo.InvariantCulture);
            Grid.SetColumn(preset, amounts.Children.Count);
            amounts.Children.Add(preset);
        }
        amounts.Bind(IsEnabledProperty, _stake.GetObservable(IsEnabledProperty));
        var amountRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap,
            Children = { amounts, _liveGate } };
        Grid.SetColumn(_liveGate, 1);
        amounts.MaxWidth = _stake.MaxWidth + UiScale.Navigation;
        var submit = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"),
            Children = { _yes, _no, _quoteOrder, _preview } };
        Grid.SetColumn(_preview, 1);
        _context.TextWrapping = _estimate.TextWrapping = _edge.TextWrapping = TextWrapping.Wrap;
        _context.TextTrimming = _estimate.TextTrimming = _edge.TextTrimming = TextTrimming.None;
        var order = new StackPanel { Spacing = UiScale.Gap, Margin = UiScale.PanelPadding,
            Children = { directions, _switchPoly, amountRow, _estimate, _orderNote, submit } };
        var source = new StackPanel { Spacing = UiScale.Inset, Margin = UiScale.PanelPadding,
            Children = { probabilities, _edge, _advice, _gateHint } };
        return PricingLayout(left, _detail, _refreshEntry, details, _budget, order, source);
    }

    private static Control Observation(Control actions, WorkspaceTabs tabs, TextBox search, Control events, TextBlock stamp, TextBlock extra)
    {
        var filters = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit, Children = { tabs, search } };
        search.Margin = new Thickness(0, UiScale.Unit, UiScale.Gap, UiScale.Unit);
        Grid.SetColumn(search, 1);
        var metadata = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit, Margin = UiScale.FieldPadding, Children = { stamp, extra } };
        Grid.SetColumn(extra, 1);
        return UiFactory.BentoPane("事件观察", actions, Vertical(filters, Vertical(events, metadata, "*,Auto", 0), gap: 0));
    }

    private static Control PricingLayout(Control left, ScrollViewer scroll, Control refresh, Control details, Control budget, Control order, Control source)
    {
        scroll.AllowAutoHide = false;
        scroll.Margin = new Thickness(0, 0, -UiScale.Gap, 0);
        scroll.Content = new StackPanel { Spacing = UiScale.Gap, Margin = new Thickness(0, 0, UiScale.Gap, 0), Children =
        {
            UiFactory.BentoPane("事件定价", refresh, details),
            UiFactory.BentoPane("手动模拟", budget, order),
            UiFactory.BentoPane("模型复核", source),
        } };
        return Columns(left, scroll, 1.65, 370);
    }

    private Control BuildLedger()
    {
        _gridOpen.SetColumns(new("持仓事件", 0, 3.2f), new("方向", 0, .8f), new("金额", 0, 1.1f, GridColKind.Numeric),
            new("入场", 0, 1, GridColKind.Numeric), new("当前", 0, 1, GridColKind.Numeric), new("浮盈", 0, 1.1f, GridColKind.Pnl));
        _gridOpen.SelectionChanged += item =>
        {
            _position = item is JsonElement row ? row : default;
            _exitQuote = null;
            _exitRequested = false;
            _contextVersion++;
            UpdateActions();
        };
        _refreshExit.Click += async (_, _) => await RefreshBookAsync(true);
        _gridSettled.SetColumns(new("结算时间", 0, 1.6f), new("事件", 0, 3.5f), new("方向", 0, .75f), new("结果", 0, 1),
            new("金额", 0, 1, GridColKind.Numeric), new("已实现", 0, 1, GridColKind.Pnl), new("模型评分", 0, 1, GridColKind.Numeric),
            new("市场评分", 0, 1, GridColKind.Numeric));
        _btnCloseEarly.Click += async (_, _) => await CloseEarlyAsync();
        _archive.Click += async (_, _) => await ResetAsync(true);
        _reset.Click += async (_, _) => await ResetAsync(false);
        var holdings = UiFactory.BentoPane("模拟持仓", Row(_refreshExit, _btnCloseEarly), Vertical(_gridOpen, _exitNote, "*,Auto", 0));
        var upper = Columns(holdings, UiFactory.BentoPane("累计已实现盈亏", _ledgerPnlChart), 1.64);
        return Vertical(upper, UiFactory.BentoPane("已结算事件", Row(_ledgerStats, _archive, _reset), _gridSettled), "*,*");
    }

    private Control BuildPillars()
    {
        _gridArb.SetColumns(new("组合", 0, 3), new("腿数", 0, .83f, GridColKind.Numeric), new("单位成本", 0, 1.2f, GridColKind.Numeric),
            new("测算收益率", 0, 1.25f, GridColKind.Pnl), new("组合状态", 0, 1.15f, GridColKind.Badge));
        _gridArb.SelectionChanged += item => { _opportunity = (JsonElement)item!; _contextVersion++; UpdateActions(); };
        _basketStake.PropertyChanged += (_, e) => { if (e.Property == TextBox.TextProperty) { _contextVersion++; UpdateActions(); } };
        _basket.Click += async (_, _) => await BasketAsync();
        var scan = Run("扫描组合", () => RunActionAsync("/api/prediction/arb-scan", new { }, "组合扫描已完成"));
        var note = new TextBlock { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(12), Classes = { "caption" },
            Text = "按扫描时的全部合约价格估算。各腿成交时点不同，成本、深度与结算规则均可能变化。仅支持模拟账本。" };
        var table = Vertical(Vertical(_gridArb, note, "*,Auto", 0), Row(Note("  模拟金额  ·  美元"), _basketStake, _basket, _arbNote), "*,Auto", 0);
        table.Margin = new Thickness(0, 0, 0, 10);
        return Columns(UiFactory.BentoPane("组合机会", scan, table), UiFactory.BentoPane("按策略统计", _pillarBars), 1.8);
    }

    private readonly TextBlock _gateHint = new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _accessNote = new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap };
    private readonly Button _access = Action("开启预测实盘", "primary");
    private readonly TextBox _confirmLive = new() { Watermark = "输入“确认实盘”" };
    private readonly TextBox _otp = new() { Watermark = "动态口令", PasswordChar = '●', MaxLength = 6 };
    private readonly CheckBox _acceptLive = new() { Content = "已阅读手册，理解真实交易可能损失资金", IsEnabled = false };

    private static bool CompleteReport(JsonElement report, JsonElement config)
    {
        var checks = report.GetArr("checks");
        int passed = checks.Count(row => Flag(row, "passed") == true);
        return checks.Count > 0 && report.GetDouble("total_checks") == checks.Count
            && report.GetDouble("passed_count") == passed && checks.All(c => Flag(c, "passed").HasValue)
            && checks.All(c => c.GetStr("id").Length > 0) && checks.Select(c => c.GetStr("id")).Distinct().Count() == checks.Count &&
            report.GetStr("provider") == config.GetStr("prediction_live_provider") && report.GetStr("provider").Length > 0;
    }

    private static bool CanArm(JsonElement data)
    {
        var config = data.GetObj("config");
        var gate = data.GetObj("live_gate");
        return Inactive(config) && config.GetStr("prediction_live_provider") is "polymarket" or "binance_prediction"
            && Limit(config) is double cap and >= 1 && Math.Round(cap, 2) == cap && cap <= gate.GetDouble("single_order_cap_usd")
            && Flag(gate, "vault_enrolled") == true && Flag(gate, "vault_unsealed") == true
            && CompleteReport(gate, config) && Flag(gate, "live_unlocked") == true
            && gate.GetArr("checks").All(c => Flag(c, "passed") == true);
    }

    private void ResetAccess()
    {
        _acceptLive.IsChecked = _acceptLive.IsEnabled = false;
        _confirmLive.Text = _otp.Text = "";
    }

    private Control BuildAccess()
    {
        var manual = Run("阅读实盘手册", async () =>
        {
            ResetAccess();
            int version = _contextVersion;
            var docs = await _host.Api.GetAsync("/api/docs/manuals");
            if (!Current || version != _contextVersion || _host.PrivacyMasked) return;
            string text = docs.Data.GetStr("live_manual_md");
            if (!docs.Ok || !MarketChannel.Confirmed(docs.Data, "ok") || string.IsNullOrWhiteSpace(text))
            { _host.Toast("手册读取失败，请重试", "warn"); return; }
            if (await PrismDialog.ShowConfirmAsync("实盘交易手册", text, PrismDialogTone.Warning, "已阅读") &&
                Current && version == _contextVersion && !_host.PrivacyMasked) _acceptLive.IsEnabled = true;
        });
        _access.Click += async (_, _) =>
        {
            if (!Current || _busy || _host.PrivacyMasked) return;
            const string path = "/api/prediction/live-mode";
            if (Flag(Config, "prediction_live_enabled") == true)
            {
                await RunActionAsync(path, new { mode = "paper" }, "预测实盘已关闭", "关闭预测实盘授权？此操作不会平仓。",
                    receipt: d => Flag(d, "prediction_live_enabled") == false);
                return;
            }
            if (!CanArm(_data) || !_acceptLive.IsEnabled || _acceptLive.IsChecked != true || _confirmLive.Text != "确认实盘"
                || _otp.Text is not { Length: 6 } code || !code.All(char.IsAsciiDigit))
            { _host.Toast("请核对准入条件、手册、风险确认、确认短语和六位动态口令", "warn"); return; }
            string provider = Config.GetStr("prediction_live_provider");
            double? cap = Limit(Config);
            ResetAccess();
            await RunActionAsync(path, new { mode = "live", prediction_live_provider = provider, prediction_max_stake_usd = cap,
                confirm_phrase = "确认实盘", live_manual_read = true, acknowledge_risk = true, totp_code = code },
                "预测实盘已授权", $"允许 {provider} 使用真实资金交易？单笔上限 {Money(cap)}。", CanArm,
                d => Flag(d, "prediction_live_enabled") == true && d.GetStr("prediction_live_provider") == provider && Limit(d) == cap);
        };
        var fields = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Gap, Children = { _confirmLive, _otp } };
        Grid.SetColumn(_otp, 1);
        return UiFactory.BentoPane("预测实盘授权", manual, new StackPanel { Margin = new Thickness(UiScale.Gap),
            Spacing = UiScale.Gap, Children = { _accessNote, fields, _acceptLive, _access } });
    }

    private Control BuildGate()
    {
        _gridGate.SetColumns(new("核验项目", 0, 2.25f), new("状态", 0, .85f, GridColKind.Badge), new("当前依据", 0, 2.5f));
        _parameters.SetColumns(new("策略约束", 0, 1.4f), new("当前配置", 0, 1, GridColKind.Text, GridColAlign.Right));
        var backtest = Run("比特币五分钟回测", RunBacktestAsync);
        var left = Vertical(UiFactory.BentoPane("服务端准入核验", _gateSummary, _gridGate),
            UiFactory.BentoPane("逐笔布赖尔评分  ·  已结算", backtest, _brierCurveChart), "*,*");
        return Columns(left, Vertical(UiFactory.BentoPane("预测策略参数", _parameters), BuildAccess(), "*,Auto"), 1.76);
    }

    public void ApplyTheme(bool light, bool glass)
    {
        _pillarBars.IsLightTheme = _ledgerPnlChart.IsLightTheme = _brierCurveChart.IsLightTheme = light;
        _ledgerPnlChart.IsGlassBackdrop = _brierCurveChart.IsGlassBackdrop = glass;
    }

    private void SwitchTab(string key)
    {
        if (SelectThird(key)) return;
        if (!_panels.TryGetValue(key, out var page)) return;
        if (_activeTab != key) { _contextVersion++; ResetAccess(); }
        _tabs.Select(_activeTab = key);
        _pane.Content = page;
        if (_usingBinance) SelectVenue(false);
        StartPair();
        MotionEngine.PlayTabCrossFade(page);
        UpdateActions();
    }

    private void SelectFilter(string filter)
    {
        _filters.Select(_filter = filter);
        ApplyFilter();
    }

    public void OnLocaleChanged()
    {
        Render();
        if (_usingBinance && _openMarkets.Count > 0)
        {
            FilterContracts();
            _ = TranslateMarkets(_listVersion);
        }
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (!Current || silent && _busy) return;
        if (_third.IsVisible) { if (!silent) await _third.RefreshAsync(); return; }
        var sources = PredictionSources.Read();
        if (sources != _sources)
        {
            _sources = sources;
            _binancePaper = sources.Paper;
            _venueOverride = null;
            SelectVenue(sources.Binance);
        }
        int revision = ++_revision;
        var overview = _host.Api.GetSwrAsync("/api/prediction/overview", TimeSpan.FromSeconds(4), !silent, true, 12);
        var detail = _host.Api.GetSwrAsync("/api/prediction/route-a/status", TimeSpan.FromSeconds(15), !silent, true, 12);
        var result = await overview;
        if (!Current || revision != _revision) return;
        if (!result.Ok || !Same(Config, result.Data.GetObj("config"))) ResetAccess();
        _data = result.Ok && MarketChannel.Confirmed(result.Data, "ok") ? result.Data : default;
        _route = default;
        if (!detail.IsCompleted && _data.ValueKind == JsonValueKind.Object) Render();
        var route = await detail;
        if (!Current || revision != _revision || _busy && silent) return;
        _route = _data.ValueKind == JsonValueKind.Object && route.Ok && route.Data.GetBool("ok", true) ? route.Data : default;
        Render();
    }

    private static bool? Flag(JsonElement row, string field) => row.TryProp(field, out var v) && v.ValueKind is JsonValueKind.True or JsonValueKind.False ? v.GetBoolean() : null;
    private static string Number(double? value, string pattern = "0.00", string suffix = "") => value is double v ? v.ToString(pattern) + suffix : "—";
    private static string Prob(double? value) => Number(PredictionEvent.Probability(value) * 100, "0.00", "%");
    private static string Side(string code) => code switch { "BET_YES" or "YES" => "是", "BET_NO" or "NO" => "否", _ => "—" };
    private static string Clock(string time) => DateTimeOffset.TryParse(time, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var d)
        ? d.AtDisplayZone().ToString("MM-dd HH:mm") : "—";
    private string Money(double? value) => value is double number ? _host.MaskAmount(JsonExt.FmtUsd(number)) : "—";

    private static string Title(JsonElement row)
    {
        string raw = row.GetStr("question", "title", "question_zh");
        if (LocaleService.IsEnglish && raw.Length > 0) return raw;
        return TranslateEventTitleCn(row.GetStrOr("question_zh", raw));
    }

    private void Render()
    {
        var scan = _data.GetObj("scan");
        var gate = _data.GetObj("live_gate");
        var stats = gate.GetObj("significance");
        _events = PredictionEvent.Read(_data, _route);
        _topEvent = _events.Where(e => e.Edge > 0 && !e.Conflict).MaxBy(e => e.Edge);
        _kEqVal.Text = Money(Ledger.GetDouble("equity_usd"));
        _kEqSub.Text = $"可用 {Money(Ledger.GetDouble("cash_usd"))}   已实现 {Money(Ledger.GetDouble("realized_pnl_usd"))}";
        double? score = stats.GetDouble("model_brier_mean") ?? Ledger.GetDouble("brier_score");
        _kBrierVal.Text = Number(PredictionEvent.Probability(score), "0.0000");
        _kBrierSub.Text = $"市场 {Number(stats.GetDouble("market_brier_mean"), "0.0000")}   配对样本 {stats.GetStrOr("n", "—")}";
        _kSigVal.Text = scan.TryProp("rows", out _) || _events.Count > 0 ? _events.Count.ToString() : "—";
        _kSigSub.Text = $"期权定价 {_events.Count(e => e.HasSurface)} 项   正净优势 {_events.Count(e => e.Edge > 0)} 项";
        _badgeClob.Text = $"已核实快照  {_events.Count(e => e.Verified)} / {_events.Count}";
        _scanTime.Text = $"上次扫描  {Clock(scan.GetStr("generated_utc", "updated_at", "scanned_at"))}";
        var surface = _route.GetObj("deribit_surface").GetObj("surfaces");
        string Iv(string key) => Number(surface.GetObj(key).GetDouble("atm_iv_pct"), "0.0", "%");
        _iv.Text = $"平值隐波   BTC {Iv("BTC")}    ETH {Iv("ETH")}";
        _opportunity = default;
        RenderLedger();
        RenderPillars();
        RenderGate(gate);
        ApplyFilter();
    }

    private PredictionEvent? _topEvent;

    private void ApplyFilter()
    {
        string search = _txtSearch.Text?.Trim() ?? "";
        var visible = _events.Where(e => (_filter == "all" || _filter == "options" && e.HasSurface || _filter == "edge" && e.Edge > 0) &&
            (search.Length == 0 || Title(e.Row).Contains(search, StringComparison.OrdinalIgnoreCase) || e.Id.Contains(search, StringComparison.OrdinalIgnoreCase)
                || e.Row.GetStr("question").Contains(search, StringComparison.OrdinalIgnoreCase)
                || e.Row.GetStr("underlying_symbol", "asset").Contains(search, StringComparison.OrdinalIgnoreCase))).ToList();
        _eventGrid.SetRows(visible, e => [Title(e.Row), Prob(e.Market), Prob(e.Model), Number(e.Edge, "+0.00;-0.00;0.00", "%"),
            e.Conflict ? "待核" : e.Side == "" ? "观察" : Side(e.Side)]);
        SelectEvent(visible.FirstOrDefault(e => e.Key == _selected?.Key) ?? visible.FirstOrDefault());
    }

    private void SelectEvent(PredictionEvent? ev)
    {
        if (ev?.Key != _selected?.Key || ev != null && _selected != null && !Same(ev.Row, _selected.Row))
        {
            _contextVersion++;
            _entryQuote = null;
            _entryRequested = false;
            _entryProblem = "";
            if (ev?.Key != _selected?.Key || ev?.Side != _selected?.Side)
                _entrySide = ev?.Side == "NO" ? "NO" : "YES";
        }
        if (ev?.Key != _selected?.Key)
        {
            _detail.Offset = default;
            double suggested = ev?.Row.GetDouble("suggested_stake_usd") ?? 0;
            double available = Math.Min(Limit(Config) ?? 0, Ledger.GetDouble("cash_usd") ?? 0);
            double amount = Math.Min(suggested > .50 ? suggested : 5, Math.Floor(available * 100) / 100);
            _stake.Text = !_host.PrivacyMasked && ev != null && amount > .50 ? amount.ToString("0.00", CultureInfo.InvariantCulture) : null;
        }
        bool changed = _selected?.Key != ev?.Key || _selected?.Condition != ev?.Condition ||
            _selected?.CanQuote("YES") != ev?.CanQuote("YES") ||
            _selected?.Row.GetStr("end_date") != ev?.Row.GetStr("end_date") ||
            _selected?.Token("YES") != ev?.Token("YES") || _selected?.Token("NO") != ev?.Token("NO");
        _selected = ev;
        if (changed) StartPair();
        _eventGrid.Highlight(ev);
        _title.Text = ev != null ? Title(ev.Row) : "选择一个事件";
        _marketBar.Value = ev?.Market ?? 0;
        _modelBar.Value = ev?.Model ?? 0;
        _marketBar.IsVisible = ev?.Market != null;
        _modelBar.IsVisible = ev?.Model != null;
        _prob.Text = Prob(ev?.Market);
        _model.Text = Prob(ev?.Model);
        var row = ev?.Row ?? default;
        _context.Text = ev == null ? "暂无市场扫描结果" :
            $"{TranslateCategoryCn(row.GetStr("category", "underlying_symbol", "asset"))}   ·   到期  {Clock(row.GetStr("end_date"))}";
        ToolTip.SetTip(_context, ev?.Id);
        _edge.Text = $"概率差  {Number((ev?.Model - ev?.Market) * 100, "+0.00;-0.00;0.00", " 个百分点")}     净优势  {Number(ev?.Edge, "+0.00;-0.00;0.00", "%")}";
        string model = TranslateSourceCn(row.GetStr("model_source", "source", "strategy_pillar"));
        string summary = row.GetStr("summary_zh", "summary");
        _advice.Text = ev == null ? "" : $"{model}   ·   {row.GetStrOr("venue", "渠道未知")}\n{summary}".TrimEnd();
        UpdateActions();
    }

    private void RenderLedger()
    {
        _gridSettled.Clear();
        _ledgerPnlChart.SetData([]);
        _brierCurveChart.SetData([]);
        _ledgerStats.Text = "";
        var open = _host.PrivacyMasked ? [] : Ledger.GetArr("positions", "open_positions");
        var old = _position;
        _position = open.FirstOrDefault(p => SameHolding(old, p));
        if (_position.ValueKind != JsonValueKind.Object)
        {
            if (old.ValueKind == JsonValueKind.Object) _contextVersion++;
            _exitRequested = false;
            _exitQuote = null;
        }
        _gridOpen.SetRows(open, p =>
        [
            Title(p), Side(p.GetStr("side")), Money(p.GetDouble("stake_usd", "cost_usd")),
            Prob(p.GetDouble("entry_prob")), Prob(p.GetDouble("current_prob")),
            Number(p.GetDouble("unrealized_pnl_usd", "pnl_usd"), "+0.00;-0.00;0.00"),
        ]);
        _gridOpen.Highlight(_position.ValueKind == JsonValueKind.Object ? _position : null);
        if (_host.PrivacyMasked) return;
        var settlements = Ledger.GetArr("settled", "settled_trades");
        string Date(JsonElement r) => r.GetStr("settled_utc", "settled_at", "closed_at");
        double? Pnl(JsonElement r) => r.GetDouble("pnl_usd", "realized_pnl_usd");
        var sorted = settlements.Select(row => (Row: row, Timestamp: DateTimeOffset.TryParse(Date(row), CultureInfo.InvariantCulture,
            DateTimeStyles.AssumeUniversal, out var date) ? date : (DateTimeOffset?)null)).OrderBy(p => p.Timestamp).ToList();
        _ledgerStats.Text = $"结算 {sorted.Count} 笔";
        _gridSettled.SetRows(sorted.AsEnumerable().Reverse().Select(x => x.Row), r =>
        [
            Clock(Date(r)), Title(r), Side(r.GetStr("side")),
            r.GetBool("resolution_void") ? "作废" : r.GetStr("close_reason").Length > 0 ? "提前平仓" :
                Flag(r, "outcome_won") switch { true => "命中", false => "未中", _ => "—" },
            Money(r.GetDouble("stake_usd")), Number(Pnl(r), "+0.00;-0.00;0.00"),
            Number(r.GetDouble("model_brier"), "0.0000"), Number(r.GetDouble("market_brier"), "0.0000"),
        ]);
        if (sorted.Count >= 2 && sorted.All(p => p.Timestamp.HasValue && Pnl(p.Row).HasValue))
        {
            double total = 0;
            var curve = sorted.Select(x => total += Pnl(x.Row)!.Value).ToArray();
            _ledgerPnlChart.SetData([new ChartSeries("结算", Color.Parse("#3989FA"), curve, true)],
                sorted.Select(x => Clock(Date(x.Row))).ToList(), prefix: "$");
        }
        var pairs = sorted.Where(x => x.Timestamp.HasValue && !x.Row.GetBool("resolution_void"))
            .Select(x => (Label: Clock(Date(x.Row)), Model: PredictionEvent.Probability(x.Row.GetDouble("model_brier")),
                Market: PredictionEvent.Probability(x.Row.GetDouble("market_brier"))))
            .Where(x => x.Model.HasValue && x.Market.HasValue).ToList();
        if (pairs.Count >= 2)
            _brierCurveChart.SetData([new ChartSeries("模型", Color.Parse("#438CFF"), pairs.Select(x => x.Model!.Value).ToArray()),
                new ChartSeries("市场", Color.Parse("#E29B30"), pairs.Select(x => x.Market!.Value).ToArray())], pairs.Select(x => x.Label).ToList());
    }

    private static bool CanSimulateBasket(JsonElement entry) => entry.GetStr("arb_id").Length > 0 &&
        Flag(entry, "executable") == true && !entry.GetBool("observe_only") && Flag(entry, "all_legs_clob_verified") == true &&
        Flag(entry, "complete_event_verified") != false && entry.GetArr("legs").Count >= 2 && entry.GetDouble("cost_per_unit") > 0;

    private void RenderPillars()
    {
        var scan = _data.GetObj("arb_scan");
        var list = scan.GetArr("opportunities");
        _gridArb.SetRows(list, entry => [Title(entry), entry.GetStrOr("leg_count", "—"), Number(entry.GetDouble("cost_per_unit"), "0.0000"),
            Number(entry.GetDouble("guaranteed_roi_pct"), "+0.00;-0.00;0.00", "%"), CanSimulateBasket(entry) ? "可模拟" : "观察"]);
        _arbNote.Text = $"{list.Count} 项   ·   选择组合后输入金额";
        var pillars = _route.GetObj("pillar_positions");
        if (_host.PrivacyMasked || pillars.ValueKind != JsonValueKind.Object) { _pillarBars.SetItems([]); return; }
        _pillarBars.SetItems(pillars.EnumerateObject().Where(p => p.Value.GetDouble("open") >= 0).Select(p =>
        {
            string label = p.Name switch
            {
                "DERIBIT_SURFACE" => "期权定价", "TAIL_CARRY" => "尾部策略", "MANUAL" => "手动模拟",
                "COMBINATORIAL_ARB" => "组合策略", "PRISM_MIND_AUTO" => "自动策略", "LEGACY_5M" => "历史五分钟", _ => p.Name,
            };
            return new MetricBarItem(label, p.Value.GetNum("open"), p.Value.GetStr("open"));
        }));
    }

    private void RenderGate(JsonElement report)
    {
        var checks = report.GetArr("checks");
        int passed = checks.Count(row => Flag(row, "passed") == true);
        bool complete = CompleteReport(report, Config);
        var pending = checks.Where(c => Flag(c, "passed") != true).Select(c => c.GetStrOr("title", c.GetStr("id")));
        _gateHint.Text = _host.PrivacyMasked ? "已隐匿" : !complete ? "预测实盘 · 等待服务端核验" :
            $"预测实盘 · {SwitchValue("prediction_live_enabled")}    准入 {passed}/{checks.Count}\n" +
            (passed < checks.Count ? "待通过    " + string.Join("、", pending) : "在「预测实盘」核对授权，事件订单仅模拟。");
        _access.Content = Flag(Config, "prediction_live_enabled") == true ? "关闭预测实盘" : "开启预测实盘";
        _accessNote.Text = Flag(Config, "prediction_live_enabled") == true ? "已授权，事件页仍仅模拟" :
            Flag(Config, "prediction_auto_enabled") == true ? "请先暂停自动模式" :
            Flag(report, "vault_unsealed") == false ? "请先在设置中解锁金库" :
            !CanArm(_data) ? "请核对单笔上限并完成左侧准入核验" : "请阅读手册，核对单笔上限后确认风险";
        _kGateVal.Text = complete ? $"{passed} / {checks.Count}" : "待核实";
        _kGateSub.Text = complete && passed == checks.Count && Flag(report, "live_unlocked") == true ? "准入检查通过" : "未确认全部通过";
        _gateSummary.Text = $"预测实盘  ·  {SwitchValue("prediction_live_enabled")}";
        _gridGate.SetRows(checks, row =>
        [
            row.GetStrOr("title", row.GetStr("id")), Flag(row, "passed") switch { true => "通过", false => "未通过", _ => "待核实" },
            _host.PrivacyMasked ? "已隐匿" : row.GetStrOr("current", "—"),
        ]);
        string SwitchValue(string key) => Flag(Config, key) switch { true => "已开启", false => "已关闭", _ => "待核实" };
        _parameters.SetRows(new string[][]
        {
            ["预测渠道", Config.GetStr("prediction_live_provider") switch { "binance_prediction" => "币安", "polymarket" => "Polymarket", _ => "—" }],
            ["自动模式", SwitchValue("prediction_auto_enabled")],
            ["扫描间隔", Number(Config.GetDouble("prediction_auto_interval_sec"), "0.##", " 秒")],
            ["起始模拟本金", Money(Config.GetDouble("prediction_paper_capital_usd"))],
            ["单笔金额上限", Money(Config.GetDouble("prediction_max_stake_usd"))],
            ["单日亏损限制", Number(Config.GetDouble("prediction_daily_loss_cap_pct"), "0.##", "%")],
            ["最小净优势", Number(Config.GetDouble("prediction_min_edge_pct"), "0.##", "%")],
            ["自动执行净优势", Number(Config.GetDouble("prediction_auto_min_edge_pct"), "0.##", "%")],
            ["凯利仓位系数", Number(Config.GetDouble("prediction_kelly_fraction"), "0.###")],
            ["最大持仓数", Config.GetStrOr("prediction_auto_max_open", "—")],
            ["要求二级盘口", SwitchValue("prediction_require_clob_l2")],
            ["短周期仅观察", SwitchValue("prediction_short_shadow_only")],
        }, row => row);
    }

    private static string TranslateSourceCn(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "模型来源待核";
        string u = raw.Trim().ToUpperInvariant();
        if (u.Contains("BAYES_QUANT")) return "贝叶斯量化定价";
        if (u.Contains("DERIBIT")) return "Deribit 期权隐波";
        if (u.Contains("LLM") || u.Contains("SUPERFORECAST")) return "AI 预测模型";
        if (u.Contains("TAIL_CARRY")) return "尾部定价";
        if (u.Contains("ARB")) return "组合套利雷达";
        if (u.Contains("ROUTE_A")) return "多策略定价";
        return raw;
    }

    private static string TranslateCategoryCn(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "综合事件";
        var parts = raw.Split([',', '/', '|'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        var outTags = new List<string>();
        foreach (var p in parts)
        {
            string lo = p.ToLowerInvariant();
            if (lo.StartsWith("reward") || lo.StartsWith("ends ") || double.TryParse(lo, out _)) continue;
            string mapped = lo switch
            {
                "iran" => "伊朗",
                "cuba" => "古巴",
                "venezuela" => "委内瑞拉",
                "fomc" => "联邦公开市场委员会",
                "tech" => "科技",
                "games" => "比赛",
                "bitcoin" => "比特币",
                "crypto prices" => "加密货币价格",
                "trump" => "特朗普",
                "israel" => "以色列",
                "ukraine" => "乌克兰",
                "russia" => "俄罗斯",
                "china" => "中国",
                "us" or "usa" or "united states" => "美国",
                "politics" or "elections" => "国际政治",
                "geopolitics" or "middle east" => "地缘局势",
                "movies" or "film" => "影视",
                "culture" or "pop culture" or "entertainment" => "文娱",
                "sports" => "体育赛事",
                "economy" or "macro" or "finance" => "宏观经济",
                "fed" or "rates" => "美联储利率",
                "crypto" => "加密市场",
                "ai" => "AI 算力",
                "h100" => "H100 GPU",
                "trump-machado" => "美洲政局",
                "the odyssey" => "院线电影",
                "event" => "综合事件",
                _ => p,
            };
            if (!outTags.Contains(mapped)) outTags.Add(mapped);
            if (outTags.Count >= 2) break;
        }
        return outTags.Count > 0 ? string.Join(" · ", outTags) : "综合事件";
    }

    private static readonly (string Pattern, string Replacement)[] EventTitleZhRules =
    [
        (@"\bRepublican Presidential Nominee\b", "共和党总统候选人提名"),
        (@"\bDemocratic Presidential Nominee\b", "民主党总统候选人提名"),
        (@"\bFrench Presidential Election Winner\b", "法国总统大选最终胜者"),
        (@"\bFrench Presidential Election\b", "法国总统大选"),
        (@"\bFed Decision\b", "美联储利率决议"),
        (@"\bWhich company has (?:the )?best AI model\b", "哪家公司拥有最强 AI 模型"),
        (@"\bElon Musk # tweets\b|\bElon Musk tweets\b", "马斯克推文发布条数"),
        (@"\bHigher Bracket\b", "高档区间"),
        (@"\bWill (?:the price of )?Bitcoin dip to\b", "比特币是否会跌至"),
        (@"\bWill (?:the price of )?Bitcoin reach\b", "比特币能否触及"),
        (@"\bWill (?:the price of )?Bitcoin be above\b", "比特币是否高于"),
        (@"\bWill (?:the price of )?Bitcoin be below\b", "比特币是否低于"),
        (@"\bWill (?:the price of )?Ethereum dip to\b", "以太坊是否会跌至"),
        (@"\bWill (?:the price of )?Ethereum reach\b", "以太坊能否触及"),
        (@"\bWill (?:the price of )?Ethereum be above\b", "以太坊是否高于"),
        (@"\bWill (?:the price of )?Ethereum be below\b", "以太坊是否低于"),
        (@"\bWill (?:the price of )?Solana dip to\b", "Solana 是否会跌至"),
        (@"\bWill (?:the price of )?Solana reach\b", "Solana 能否触及"),
        (@"\bWill (?:the price of )?Solana be above\b", "Solana 是否高于"),
        (@"\bthe price of\b", ""),
        (@"\bBitcoin\b", "比特币"),
        (@"\bEthereum\b", "以太坊"),
        (@"\bdip to\b", "跌至"),
        (@"\breach\b", "触及"),
        (@"\bbe above\b", "高于"),
        (@"\bbe below\b", "低于"),
        (@"\bIsrael\s*x\s*Iran\b", "以色列与伊朗"),
        (@"\bIran\s*x\s*Israel\b", "伊朗与以色列"),
        (@"\bcontinues through\b", "延续至"),
        (@"\bholds? through\b", "维持至"),
        (@"\bthe average Ornn H100 rental price in\b", "Ornn H100 平均算力租金于"),
        (@"\bthe average\b|\baverage\b", "平均"),
        (@"\bOrnn H100\b", "Ornn H100 算力"),
        (@"\brental price\b", "租金价格"),
        (@"\bSpider-Man:\s*Brand New Day\b", "《蜘蛛侠：崭新之日》"),
        (@"""?Avengers:\s*Doomsday""?", "《复仇者联盟：毁灭日》"),
        (@"\bOpening Weekend Box Office\b", "首周末票房"),
        (@"\bBox Office\b", "票房"),
        (@"\bthe top grossing movie of\b|\btop grossing movie of\b", "年度票房冠军电影"),
        (@"\bNicol[aá]s Maduro\b", "尼古拉斯·马杜罗"),
        (@"\bthe leader of Venezuela\b|\bleader of Venezuela\b", "委内瑞拉最高领导人"),
        (@"\bVenezuela\b", "委内瑞拉"),
        (@"\bby the end of\b|\bend of\b", "底前"),
        (@"\bat least\b", "至少达到"),
        (@"\bmore than\b", "超过"),
        (@"\bless than\b", "低于"),
        (@"\$?(\d+(?:\.\d+)?)m\b", "$1 百万美元"),
        (@"\$?(\d+(?:\.\d+)?)b\b", "$1 十亿美元"),
        (@"\bin December\s+(\d{4})\b", "$1 年 12 月"),
        (@"\bby\s+(\d+\s*月\s*\d+\s*日),?\s*(\d{4})\b", "于 $2 年 $1 前"),
        (@"\bon\s+(\d+\s*月\s*\d+\s*日)\b", "于 $1"),
        (@"\bin\s+(\d+\s*月)\b", "于 $1"),
        (@"\bDecember\s+(\d{1,2})\b", "12 月 $1 日"),
        (@"\bJanuary\s+(\d{1,2})\b", "1 月 $1 日"),
        (@"\bFebruary\s+(\d{1,2})\b", "2 月 $1 日"),
        (@"\bMarch\s+(\d{1,2})\b", "3 月 $1 日"),
        (@"\bApril\s+(\d{1,2})\b", "4 月 $1 日"),
        (@"\bMay\s+(\d{1,2})\b", "5 月 $1 日"),
        (@"\bJune\s+(\d{1,2})\b", "6 月 $1 日"),
        (@"\bJuly\s+(\d{1,2})\b", "7 月 $1 日"),
        (@"\bAugust\s+(\d{1,2})\b", "8 月 $1 日"),
        (@"\bSeptember\s+(\d{1,2})\b", "9 月 $1 日"),
        (@"\bOctober\s+(\d{1,2})\b", "10 月 $1 日"),
        (@"\bNovember\s+(\d{1,2})\b", "11 月 $1 日"),
        (@"\bDecember\b", "12 月"),
        (@"\bJanuary\b", "1 月"),
        (@"\bFebruary\b", "2 月"),
        (@"\bMarch\b", "3 月"),
        (@"\bApril\b", "4 月"),
        (@"\bMay\b", "5 月"),
        (@"\bJune\b", "6 月"),
        (@"\bJuly\b", "7 月"),
        (@"\bAugust\b", "8 月"),
        (@"\bSeptember\b", "9 月"),
        (@"\bOctober\b", "10 月"),
        (@"\bNovember\b", "11 月"),
        (@"\bIsrael\b", "以色列"),
        (@"\bIran\b", "伊朗"),
        (@"\bceasefire\b", "停火协议"),
        (@"\bFederal Reserve\b|\bthe Fed\b", "美联储"),
        (@"\bmovie\b|\bfilm\b", "电影"),
    ];

    private static string TranslateEventTitleCn(string raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "预测事件";
        string s = raw;
        foreach (var (pat, rep) in EventTitleZhRules)
            s = System.Text.RegularExpressions.Regex.Replace(s, pat, rep, System.Text.RegularExpressions.RegexOptions.IgnoreCase);
        s = s.Replace("是否会成为/处于", "是否会成为").Replace("?", "？");
        s = System.Text.RegularExpressions.Regex.Replace(s, @"\s{2,}", " ").Trim();
        return s;
    }

    private async Task PreviewAsync()
    {
        if (!Current || _busy || !_preview.IsEnabled || _selected is not { } ev || !Amount(_stake, out var stake) ||
            !Tradable(ev, "YES", stake) || EntryBook("YES") is not { } book) return;
        int version = _contextVersion;
        _busy = true;
        UpdateActions();
        try
        {
            var result = await _host.Api.PostAsync("/api/prediction/clob-preview",
                new { market_id = ev.Id, side = "BUY", token_id = book.Token, stake_usd = stake, best_bid = book.Bid, best_ask = book.Ask }, timeoutSec: 30);
            if (!Current || version != _contextVersion || _host.PrivacyMasked) return;
            var quote = result.Data.GetObj("maker_quote");
            var spec = result.Data.GetObj("eip712");
            double? price = quote.GetDouble("maker_limit_price");
            if (!book.Fresh || !result.Ok || !MarketChannel.Confirmed(result.Data, "ok") || result.Data.GetStr("mode") != "DRY_RUN_PREVIEW" ||
                quote.GetStr("side") != "BUY" || !MarketChannel.Confirmed(quote, "post_only") ||
                spec.GetObj("typed_data").GetObj("message").GetStr("tokenId") != book.Token ||
                price is not (> 0 and < 1) || price >= book.Ask || spec.GetObj("summary").GetDouble("stake_usd") is not > 0)
            {
                _host.Toast("盘口未通过预演校验，请重新扫描", "warn");
                return;
            }
            await PrismDialog.ShowInfoAsync("肯定方向挂单预演",
                $"{Title(ev.Row)}\n限价概率  {Prob(price)}\n预演金额  {Money(spec.GetObj("summary").GetDouble("stake_usd"))}\n\n未发送委托，费用以渠道核定为准。");
        }
        finally { _busy = false; UpdateActions(); }
    }

    private async Task RunBacktestAsync()
    {
        if (_busy) return;
        _busy = true;
        UpdateActions();
        try
        {
            var response = await _host.Api.PostAsync("/api/prediction/backtest", new { symbol = "BTCUSDT", windows = 240 }, timeoutSec: 50);
            if (!IsEffectivelyVisible) return;
            var report = response.Data;
            if (!response.Ok || !report.GetBool("ok") || report.GetStr("symbol") != "BTCUSDT")
            {
                _host.Toast("未获得比特币五分钟的有效回测结果", "warn");
                return;
            }
            var metrics = report.GetObj("metrics");
            await PrismDialog.ShowInfoAsync("比特币五分钟  ·  滚动回测",
                $"样本窗口  {report.GetStrOr("windows_evaluated", "—")}\n模型评分  {Number(metrics.GetDouble("student_t_brier"), "0.0000")}" +
                $"\n基准评分  {Number(metrics.GetDouble("market_baseline_brier"), "0.0000")}\n模拟收益  {Number(report.GetObj("simulation").GetDouble("total_return_pct"), "0.00", "%")}\n\n" +
                "基准由分钟线构造，价差和成交均为模拟。结果只用于研究。");
        }
        finally { _busy = false; UpdateActions(); }
    }

    private Task ResetAsync(bool archive)
    {
        if (_busy || !(archive ? _archive : _reset).IsEnabled) return Task.CompletedTask;
        string path = archive ? "/api/prediction/ledger/archive-v2" : "/api/prediction/reset";
        string message = archive ? "归档当前模拟账本并新建空账本" : "重置当前模拟账本，清空持仓和结算历史";
        var ledger = Ledger;
        return RunActionAsync(path, new { }, "已更新预测模拟账本",
            $"{message}。同时会重置模拟做市状态。\n\n起始资金  {Money(Config.GetDouble("prediction_paper_capital_usd"))}\n请确认已保留所需记录。",
            fresh => Same(fresh.GetObj("ledger"), ledger) && Inactive(fresh.GetObj("config")),
            data => data.GetObj("ledger").ValueKind == JsonValueKind.Object);
    }

    private void OnPrivacyChanged(bool masked)
    {
        if (_third.IsVisible) _ = _third.RefreshAsync();
        if (_usingBinance) SelectVenue(true);
        _contextVersion++;
        if (masked)
        {
            ResetAccess();
            _stake.Text = _basketStake.Text = "";
            _entryQuote = null;
            _entryRequested = false;
        }
        Render();
    }

    public void Dispose()
    {
        ResetAccess();
        _closed = true;
        _third.Stop();
        _contextVersion++;
        _revision++;
        _freshness.Stop();
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
        _venueVersion++;
    }
}
