using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class HomeView
{
    private readonly Dictionary<string, Button> _curves = new();
    private readonly Dictionary<int, Button> _windows = new();
    private readonly TextBlock _balanceLabel = new() { Text = "可用现金", Classes = { "caption" } };
    private readonly TextBlock _returnLabel = new() { Text = "累计收益率", Classes = { "caption" } };
    private readonly TextBlock _rangeHigh = new() { FontSize = UiScale.Heading, Classes = { "mono" } };
    private readonly TextBlock _rangeLow = new() { FontSize = UiScale.Heading, Classes = { "mono" } };
    private List<double> _values = [];
    private List<string> _dates = [];
    private string _curve = "equity", _updated = "";
    private int _samples;

    private SaltRegion _curveTabs = null!;

    private Border BuildPortfolioChart()
    {
        var metrics = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("1.6*,1.35*,1.1*,*,*"),
            Margin = new Thickness(0, UiScale.Gap),
        };
        int index = 0;
        foreach (var (label, amount) in new[]
        {
            ("组合净值", _txtEquity),
            ("可用现金", _txtCash),
            ("累计收益率", _txtRet),
            ("最高", _rangeHigh),
            ("最低", _rangeLow),
        })
        {
            var stack = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
            var caption = amount == _txtCash ? _balanceLabel : amount == _txtRet ? _returnLabel
                : new TextBlock { Text = label, Classes = { "caption" } };
            stack.Children.Add(caption);
            stack.Children.Add(new Viewbox { Height = UiScale.Control, StretchDirection = StretchDirection.DownOnly, Child = new RollingValue(amount),
                HorizontalAlignment = HorizontalAlignment.Left });
            var card = new Border
            {
                BorderThickness = new Thickness(index == 0 ? 0 : 1, 0, 0, 0),
                [!Border.BorderBrushProperty] = UiFactory.DynRes("PaneOutlineBrush"),
                Padding = new Thickness(UiScale.Section, 0), Child = stack
            };
            Grid.SetColumn(card, index++);
            metrics.Children.Add(card);
        }
        var toolbar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(UiScale.Unit, 0, UiScale.Section, 0) };
        var curves = new StackPanel { Orientation = Orientation.Horizontal };
        _curveTabs = new SaltRegion(curves, "tabs");
        foreach (var (id, title) in new[] { ("equity", "净值"), ("return", "区间收益"), ("drawdown", "回撤") })
        {
            var button = new Button { Content = title, Classes = { "workspace-tab" } };
            _curveTabs.Bind(button, () => SetCurve(id, _samples));
            curves.Children.Add(button);
            _curves[id] = button;
        }
        toolbar.Children.Add(_curveTabs);
        _txtChartMeta.VerticalAlignment = VerticalAlignment.Center;
        _txtChartMeta.HorizontalAlignment = HorizontalAlignment.Center;
        _txtChartMeta.TextTrimming = TextTrimming.CharacterEllipsis;
        Grid.SetColumn(_txtChartMeta, 1);
        toolbar.Children.Add(_txtChartMeta);
        var windows = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Fine };
        foreach (int n in new[] { 30, 90, 0 })
        {
            var button = new Button { Content = n == 0 ? "全部" : $"近 {n} 点", Classes = { "ghost" }, Padding = UiScale.SegmentPadding };
            button.Click += (_, _) => SetCurve(_curve, n);
            _windows[n] = button;
            windows.Children.Add(button);
        }
        Grid.SetColumn(windows, 2);
        toolbar.Children.Add(windows);
        var area = new Grid { RowDefinitions = new RowDefinitions($"{UiScale.Field},*") };
        area.Children.Add(toolbar);
        Grid.SetRow(_equityChart, 1);
        area.Children.Add(_equityChart);
        _readBroker.VerticalAlignment = VerticalAlignment.Center;
        _readBroker.Click += async (_, _) => await ReadBrokerAsync();
        windows.Children.Add(_readBroker);
        _connectBroker.Click += (_, _) => _host.NavigateToSettingsSection("tradfi-broker");
        windows.Children.Add(_connectBroker);
        SetCurve("equity", 0);
        var chart = new Border { Classes = { "bento-pane" }, Child = area };
        _metrics.Child = metrics;
        return chart;
    }

    private void SetCurve(string curve, int samples)
    {
        bool changed = curve != _curve || samples != _samples;
        _curve = curve;
        _samples = samples;
        foreach (var (key, b) in _curves) b.Classes.Set("current", key == curve);
        _curveTabs.Refresh();
        foreach (var (key, b) in _windows) UiFactory.SetExclusiveClass(b, "seg-active", "ghost", key == samples);
        DrawPerformance();
        if (changed) MotionEngine.PlayTabCrossFade(_equityChart);
    }

    private void DrawPerformance()
    {
        foreach (var button in _windows.Values) button.IsVisible = !_readBroker.IsVisible;
        foreach (var button in _curves.Values) button.IsVisible = !_connectBroker.IsVisible;
        int start = _samples == 0 ? 0 : Math.Max(0, _values.Count - _samples);
        var values = _host.PrivacyMasked ? [] : _values.Skip(start).ToList();
        var labels = _dates.Skip(start).Take(values.Count).ToList();
        bool money = _curve == "equity";
        string label = _curve switch { "return" => "区间收益", "drawdown" => "区间回撤", _ => "账户净值" };
        if (!money)
        {
            double baseline = values.FirstOrDefault(double.IsFinite);
            for (int i = 0; i < values.Count; i++)
            {
                double v = values[i];
                if (!double.IsFinite(v)) continue;
                if (_curve == "drawdown") baseline = Math.Max(baseline, v);
                values[i] = baseline > 0 ? (v / baseline - 1) * 100 : double.NaN;
            }
        }
        _txtChartMeta.Text = _host.PrivacyMasked ? "已隐匿" : values.Count == 0 ? BrokerOnly ? _updated.Length > 0 ? $"快照 {_updated}" : "快照时间未知" : "" : BrokerOnly && values.Count == 1 ? $"首次净值  {_updated}  ·  刷新后形成曲线" :
            $"{_updated}   ·   {values.Count} {LocaleService.Tr("点")}".TrimStart(' ', '·');
        _equityChart.EmptyText = _host.PrivacyMasked ? "净值已隐匿" : values.Count > 0 ?
            "缺少可计算的期初净值" : Source == "paper" && !UsePaperPerps && AccountScope.StockMode(GetActiveDomainStatus()) != "paper" ?
            "当前渠道没有匹配的模拟账本，点击顶部盘别切换数据" : Spot && !BrokerOnly ?
            (_brokerHint.Length > 0 ? _brokerHint : "点击读取现货快照，查看交易所实盘资产") : UsePaperPerps ?
            "永续模拟暂无历史净值" : _connectBroker.IsVisible && _brokerHint.Length > 0 ? _brokerHint : BrokerOnly ? "券商快照仅含当前资产，暂无历史净值" : StatusIssue switch
            {
                "读取失败" => "账户读取失败，请检查节点连接后刷新",
                "无匹配账本" => (_isCryptoMode ? _host.Accounts.CryptoName : _host.Accounts.StockName) + (_isCryptoMode ? "暂无独立账本" : "暂无策略账本，可单独读取券商持仓"),
                "渠道不匹配" or "模式未核实" => StatusIssue + "，已隐藏账户数据，请刷新",
                _ => "暂无净值记录，选择有记录的账户后可查看走势",
            };
        double low = double.PositiveInfinity, high = double.NegativeInfinity;
        foreach (double v in values)
            if (double.IsFinite(v)) { low = Math.Min(v, low); high = Math.Max(v, high); }
        string prefix = money && (Spot || !_isCryptoMode || _paperPerps.ValueKind == System.Text.Json.JsonValueKind.Object) ? "$" : "";
        string suffix = money ? "" : "%";
        string Extreme(double v) => double.IsFinite(v) ? $"{prefix}{v:N2}{suffix}" : "—";
        _rangeLow.Text = Extreme(low);
        _rangeHigh.Text = Extreme(high);
        var tone = _curve == "drawdown" ? WorkstationTheme.Loss : WorkstationTheme.Accent;
        var color = Color.Parse(_host.IsDarkTheme ? tone.Night : tone.Day);
        _equityChart.SetData(double.IsFinite(low) ? [new ChartSeries(label, color, values, true)] : [],
            labels, prefix: prefix, suffix: suffix);
    }
}
