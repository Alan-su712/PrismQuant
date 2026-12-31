using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>跨市场对照只展示公共行情和事件快照。每条曲线都从同一个交易日开始计算。</summary>
public sealed class LumenMissionControlView : UserControl, IWorkstationView, IDisposable
{
    private static readonly string[] Stocks = ["SPY", "QQQ", "NVDA", "GLD", "TLT", "IWM"];
    private static readonly string[] Tokens = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"];
    private static readonly string[] Series = ["SPY", "QQQ", "BTCUSDT", "ETHUSDT"];
    private static readonly Color[] Colors = [Color.Parse("#438BF3"), Color.Parse("#A487EB"), Color.Parse("#E5A338"), Color.Parse("#13BF99")];
    private readonly WorkstationHost _host;
    private readonly SkiaResonanceCanvas _resonanceCanvas = new();
    private readonly LineChartControl _chart = new();
    private readonly SkiaMarketGrid _gridTape = new() { FitRowHeight = 32, CellPadding = 7, EmptyText = "暂无同源成交报价" };
    private readonly SkiaMarketGrid _events = new() { FitRowHeight = 29, CellPadding = 8, EmptyText = "本次未取得预测事件" };
    private readonly TextBlock _spy = Number(), _btc = Number(), _breadth = Number(), _rates = Number();
    private readonly TextBlock _spySub = Caption(), _btcSub = Caption(), _breadthSub = Caption(), _ratesSub = Caption();
    private readonly TextBlock _curveMeta = Caption(), _eventMeta = Caption(), _quoteMeta = Caption();
    private readonly Button _orbit = new() { Content = "三维视图", Classes = { "ghost" }, FontSize = UiScale.Caption };
    private readonly MarketChannelPicker _picker;
    private readonly Grid _analysis;
    private readonly ContentControl _main = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch };
    private readonly Border _sphere;
    private readonly Dictionary<int, Button> _periods = [];
    private readonly Dictionary<string, SortedDictionary<DateOnly, double>> _curves = [];
    private int _days = 30, _version;
    private bool _light, _loading, _historyCached;

    private sealed record Observation(string Market, string Symbol, double Price, double? Change);
    private static TextBlock Number() => new() { FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, TextTrimming = TextTrimming.CharacterEllipsis };
    private static TextBlock Caption() => new() { FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };

    public LumenMissionControlView(WorkstationHost host, Action? onToggleWallboard = null)
    {
        _host = host;
        _picker = new MarketChannelPicker(host);
        var wall = new Button { Content = "全屏  F11", Classes = { "ghost" }, FontSize = UiScale.Caption };
        wall.Click += (_, _) => onToggleWallboard?.Invoke();
        var reload = new Button { Content = "刷新", Classes = { "primary" }, FontSize = UiScale.Caption };
        reload.Click += async (_, _) => await RefreshAsync(false);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { _orbit, wall, reload } };
        var bar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Inset };
        bar.Children.Add(_picker);
        Grid.SetColumn(_quoteMeta, 1);
        bar.Children.Add(_quoteMeta);
        Grid.SetColumn(actions, 2);
        bar.Children.Add(actions);

        var kpis = new Border[] {
            UiFactory.KpiGlassCard("标普 500  ·  SPY", _spy, _spySub),
            UiFactory.KpiGlassCard("比特币  ·  BTC / USDT", _btc, _btcSub),
            UiFactory.KpiGlassCard("观察清单上涨占比", _breadth, _breadthSub),
            UiFactory.KpiGlassCard("美债利差  ·  10 年减 2 年", _rates, _ratesSub) };
        var periods = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, Children = { _curveMeta } };
        foreach (int days in new[] { 7, 30, 90 })
        {
            var btn = new Button { Content = $"{days} 日", FontSize = UiScale.Caption, Padding = new Thickness(7, 2), Classes = { "seg" } };
            btn.Click += (_, _) => { _days = days; DrawHistory(); };
            periods.Children.Add(btn);
            _periods.Add(days, btn);
        }
        var chart = UiFactory.BentoPane("累计涨跌", periods, _chart);
        ToolTip.SetTip(_curveMeta, "仅取所示序列共同具有收盘价的日期，按首日收盘价归零。缺少的日期不补价，最新日线可能尚未收盘。");
        _events.SetColumns(new("预测事件", 0, 3.8f), new("市场概率", 0, 1.1f, GridColKind.Numeric),
            new("校准概率", 0, 1.1f, GridColKind.Numeric), new("差值 百分点", 0, 1.18f, GridColKind.Pnl));
        _events.RowDoubleClicked += _ => host.Navigate("prediction");
        var events = UiFactory.BentoPane("事件概率", _eventMeta, _events);
        _analysis = new Grid { RowDefinitions = new RowDefinitions("1.7*,*"), RowSpacing = UiScale.Gap };
        Grid.SetRow(events, 1);
        _analysis.Children.Add(chart);
        _analysis.Children.Add(events);
        _resonanceCanvas.NodeClicked += host.Navigate;
        _sphere = new Border { Classes = { "bento-pane" }, Child = _resonanceCanvas };
        _main.Content = _analysis;
        _orbit.Click += (_, _) =>
        {
            bool show = _main.Content == _analysis;
            var target = show ? (Control)_sphere : _analysis;
            _main.Content = target;
            _orbit.Content = show ? "返回走势" : "三维视图";
            MotionEngine.PlayTabCrossFade(target, 0);
        };
        _gridTape.SetColumns(new("标的", 0, 1.12f, GridColKind.Symbol), new("周期", 0, .74f),
            new("最新价", 0, 1.18f, GridColKind.Numeric), new("涨跌", 0, .95f, GridColKind.Pnl));
        _gridTape.RowDoubleClicked += row => { if (row is Observation r) _host.OpenSymbolInTrade(r.Market, r.Symbol); };
        var tape = UiFactory.BentoPane("观察清单", new TextBlock { Text = "双击打开图表", Classes = { "caption" } }, _gridTape);
        var split = UiFactory.BentoSplitCol();
        var body = new Grid { ColumnDefinitions = { UiFactory.ColStar(1.95, 580), UiFactory.ColFixed(8), UiFactory.ColStar(1, 330) } };
        Grid.SetColumn(split, 1);
        Grid.SetColumn(tape, 2);
        body.Children.Add(_main);
        body.Children.Add(split);
        body.Children.Add(tape);
        var work = UiFactory.MonitorLayout(body, kpis);
        Grid.SetRow(work, 1);
        Content = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Gap,
            Children = { UiFactory.CommandBar(bar), work },
        };
        _host.ChannelChanged += SourceChanged;
        RenderSummary([], default, default);
        DrawHistory();
    }

    public void ApplyTheme(bool isLight)
    {
        _light = isLight;
        _resonanceCanvas.IsLightTheme = isLight;
        _chart.IsLightTheme = isLight;
        DrawHistory();
    }

    public void ApplyFont(string cssFont) => _chart.ApplyFont(cssFont);

    private void SourceChanged(string market)
    {
        _version++;
        _loading = false;
        _picker.Sync();
        _curves.Clear();
        _historyCached = false;
        DrawHistory();
        RenderSummary([], default, default);
        if (TopLevel.GetTopLevel(this) != null) _ = RefreshAsync(false);
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (_loading && silent) return;
        _loading = true;
        int request = ++_version;
        var ttl = silent ? TimeSpan.FromSeconds(12) : TimeSpan.Zero;
        if (_curves.Count == 0) _chart.SetLoading(true, "读取各市场日线");
        try
        {
            var stock = QuoteBatch.LoadAsync(_host, "tradfi", Stocks, ttl);
            var crypto = QuoteBatch.LoadAsync(_host, "crypto", Tokens, ttl);
            var prediction = _host.Api.GetSwrAsync("/api/prediction/overview", TimeSpan.FromSeconds(25), !silent, suppressAuthEvent: true, timeoutSec: 10);
            var macro = _host.Api.GetSwrAsync("/api/research/altdata/status", TimeSpan.FromMinutes(2), !silent, suppressAuthEvent: true, timeoutSec: 10);
            var history = Task.WhenAll(Series.Select(s => LoadHistoryAsync(s, silent)));
            await Task.WhenAll(stock, crypto, prediction, macro);
            if (request != _version) return;
            var quotes = new List<Observation>();
            void Add(QuoteBatch batch, string market, string[] ids)
            {
                foreach (var symbol in ids)
                    if (batch.Quotes.TryGetValue(symbol, out var q) && q.Px > 0)
                        quotes.Add(new(market, symbol, q.Px, q.Pct));
            }
            Add(stock.Result, "tradfi", Stocks);
            Add(crypto.Result, "crypto", Tokens);
            RenderSummary(quotes, prediction.Result.Ok ? prediction.Result.Data : default, macro.Result.Ok ? macro.Result.Data : default);
            if (stock.Result.FromCache || crypto.Result.FromCache) _quoteMeta.Text += "  ·  含缓存";
            var samples = await history;
            if (request != _version) return;
            _curves.Clear();
            foreach (var sample in samples.Where(x => x.Values.Count > 1)) _curves[sample.Symbol] = sample.Values;
            _historyCached = samples.Any(x => x.Cached && x.Values.Count > 0);
            DrawHistory();
        }
        finally { if (request == _version) _loading = false; }
    }

    private async Task<(string Symbol, SortedDictionary<DateOnly, double> Values, bool Cached)> LoadHistoryAsync(string symbol, bool silent)
    {
        var channel = _host.Channel(symbol.EndsWith("USDT", StringComparison.Ordinal) ? "crypto" : "tradfi");
        var result = await _host.Api.GetSwrAsync(channel.CandleUrl(symbol, "1d", 120), TimeSpan.FromMinutes(4), !silent,
            suppressAuthEvent: true, timeoutSec: 12);
        var days = new SortedDictionary<DateOnly, double>();
        if (result.Ok && channel.AcceptsCandles(result.Data, symbol, "1d"))
        {
            foreach (var bar in result.Data.GetObj("klines").GetArr("candles"))
            {
                long t = (long)bar.GetNum("t", bar.GetNum("time", bar.GetNum("ts")));
                if (t > 100_000_000_000L) t /= 1000;
                if (t is <= 0 or > 253402300799 || bar.GetDouble("c", "close") is not double close || close <= 0) continue;
                var day = DateOnly.FromDateTime(DateTimeOffset.FromUnixTimeSeconds(t).UtcDateTime);
                days[day] = close;
            }
        }
        return (symbol, days, result.FromCache);
    }

    private void DrawHistory()
    {
        foreach (var (n, button) in _periods) UiFactory.SetExclusiveClass(button, "seg-active", "seg", _days == n);
        var days = _curves.Values.SelectMany(series => series.Keys).Distinct().Order().ToList();
        if (days.Count > 0)
        {
            var since = days[^1].AddDays(1 - _days);
            days.RemoveAll(day => day < since || !_curves.Values.All(series => series.ContainsKey(day)));
        }
        _chart.EmptyText = "至少需要两个来源序列和两个共同交易日";
        bool ready = _curves.Count >= 2 && days.Count >= 2;
        _curveMeta.Text = ready ? $"{days.Count} 个共同日期{(_historyCached ? "  ·  缓存" : "")}" : "缺少共同样本";
        var plots = new List<ChartSeries>();
        if (ready)
        {
            foreach (var (sym, values) in _curves)
            {
                var points = days.Select(day => 100 * (values[day] / values[days[0]] - 1)).ToArray();
                var index = Array.IndexOf(Series, sym);
                var color = _light ? Color.Parse(new[] { "#1D62B8", "#7151BC", "#A15C01", "#007E66" }[index]) : Colors[index];
                plots.Add(new ChartSeries(sym.Replace("USDT", ""), color, points));
            }
        }
        _chart.SetData(plots, days.Select(d => d.ToString("MM-dd")).ToList(), suffix: "%");
    }

    private void RenderSummary(List<Observation> quotes, JsonElement prediction, JsonElement macro)
    {
        var stock = quotes.FirstOrDefault(q => q.Symbol == "SPY");
        var coin = quotes.FirstOrDefault(q => q.Symbol == "BTCUSDT");
        var equityChannel = _host.Channel("tradfi");
        var coinChannel = _host.Channel("crypto");
        _spy.Text = stock == null ? "—" : "$" + QuoteDisplay.Price(stock.Price);
        _btc.Text = QuoteDisplay.Price(coin?.Price);
        _spySub.Text = $"{equityChannel.Label}  ·  当日  {QuoteDisplay.Change(stock?.Change)}";
        _btcSub.Text = $"{coinChannel.Label}  ·  24 小时  {QuoteDisplay.Change(coin?.Change)}";
        var valid = quotes.Where(q => q.Change.HasValue).ToList();
        int rising = valid.Count(q => q.Change > 0), falling = valid.Count(q => q.Change < 0);
        double? share = valid.Count == 0 ? null : 100d * rising / valid.Count;
        _breadth.Text = share.HasValue ? $"{share:F1}%" : "—";
        _breadthSub.Text = valid.Count == 0 ? "暂无有效涨跌幅" : $"涨 {rising}    平 {valid.Count - rising - falling}    跌 {falling}";
        _quoteMeta.Text = quotes.Count == 0 ? "暂无有效报价" : $"{quotes.Count} / {Stocks.Length + Tokens.Length}  有报价  ·  美股按日，加密按 24 小时";
        _gridTape.SetRows(quotes, r => [r.Symbol, r.Market == "crypto" ? "24h" : "当日",
                QuoteDisplay.Price(r.Price), QuoteDisplay.Change(r.Change)],
            r => (Math.Min(100, Math.Abs(r.Change ?? 0) * 18), Math.Sign(r.Change ?? 0)));
        double? rates = macro.GetDouble("yield_curve_2s10s_bps");
        _rates.Text = rates.HasValue ? $"{rates:+0.##;-0.##;0} bp" : "—";
        _ratesSub.Text = rates switch { < 0 => "长短端倒挂", > 0 => "长端利率较高", 0 => "长短端持平", _ => "缺少同源利率" };

        static double? Probability(double? value) => value is >= 0 and <= 1 ? value * 100 : null;
        static string Percent(double? value) => value.HasValue ? $"{value:F2}%" : "—";
        var scan = prediction.GetObj("scan");
        var events = scan.GetArr("rows").Select(r => (
            Name: LocaleService.CurrentLanguage == "en-US" ? r.GetStr("question", "title", "question_zh") : r.GetStr("question_zh", "question", "title"),
            Market: Probability(r.GetDouble("market_prob_yes", "yes_price")),
            Model: Probability(r.GetDouble("calibrated_prob_yes"))))
            .Where(r => r.Name.Length > 0 && r.Market.HasValue).OrderByDescending(r => Math.Abs(r.Model - r.Market ?? 0)).ToList();
        _events.SetRows(events, row => [row.Name, Percent(row.Market), Percent(row.Model),
            (row.Model - row.Market)?.ToString("+0.00;-0.00;0.00") ?? "—"]);
        _eventMeta.Text = events.Count == 0 ? "暂无合格样本" : $"按概率差绝对值排序  ·  {events.Count} 项";
        _resonanceCanvas.UpdateTelemetry(new ResonanceTelemetry(share, "样本上涨占比",
            $"SPY  {_spy.Text}", _spySub.Text, stock?.Change ?? 0,
            $"BTC  {_btc.Text}", _btcSub.Text, coin?.Change ?? 0,
            events.Count > 0 ? $"事件样本  {events.Count} 项" : "暂无事件报价",
            events.Count > 0 ? events[0].Name : "等待可用扫描", 0, $"{valid.Count} 项有效"));
    }

    public void Dispose()
    {
        _version++;
        _host.ChannelChanged -= SourceChanged;
    }
}
