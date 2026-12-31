using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using Extras = PrismQuantDesktop.Controls.KlineChartControl.Extras;
using Plot = PrismQuantDesktop.Controls.KlineChartControl.Plot;

namespace PrismQuantDesktop.Views;

public sealed partial class TradeView
{
    private readonly Button _secondPicker = Tool("秒线 ⌄", "Seconds ⌄");
    private readonly List<CandleBar> _secondBars = [];
    private readonly List<CandleBar> _samples = [];

    private void CollectSeconds(JsonElement book)
    {
        if (SpotSeconds || QuoteDisplay.IsOffline(book)) return;
        if (Channel.IsEquity)
        {
            _host.Resident?.SampleEquity(Channel, _symbol, book);
            SyncEquitySamples();
            return;
        }
        if (book.GetStr("tape_mode") == "tick_live")
        {
            // 只接收逐笔数据，禁止将分钟成交带当作秒线。
            long previous = _lastTapeMs;
            var ticks = book.GetArr("recent_trades").Select(row => (Ms: (long)(row.GetDouble("ts_ms") ?? 0), Px: row.GetDouble("price") ?? 0))
                .Where(t => t.Ms > previous && t.Px > 0 && double.IsFinite(t.Px) && t.Ms <= QuoteDisplay.LatestDisplayMs && MarketChannel.Fresh(t.Ms))
                .OrderBy(t => t.Ms);
            foreach (var group in ticks.GroupBy(t => t.Ms / 1000))
            {
                var last = group.Last();
                _lastTapeMs = last.Ms;
                RememberSecond(new CandleBar(group.Key, group.First().Px, group.Max(t => t.Px), group.Min(t => t.Px), last.Px, 0)
                    { SampleSession = "sample" });
            }
            return;
        }
        string source = book.GetStr("feed_source");
        if (source == "yahoo_l1_proxy" || QuoteDisplay.LastTrade(book) is not double price || price <= 0) return;
        ApplyLivePriceToChart(price, QuoteDisplay.TradeTime(book) / 1000,
            source, book.GetStr("display_trade_session", "market_session"));
    }
    private long _lastTapeMs;

    private readonly DockPanel _minutePane = new() { IsVisible = false };
    private readonly TextBlock _minuteLabel = new() { Classes = { "muted" }, Margin = UiScale.ButtonPadding };
    private readonly KlineChartControl _minuteChart = new() { IntervalLabel = "1m", ShowMacd = false, ShowMa20 = false };
    private string _samplingKey = "";

    private void ClearMinuteReference()
    {
        _minutePane.IsVisible = false;
        if (_minuteChart.HasCandles) _minuteChart.SetCandles([]);
    }

    private bool NeedsMinuteReference => _klineChart.BarCount < 12 || _host.OwnerWindow is MainWindow { Options.MinuteContext: true };

    private void UpdateMinuteVisibility() => _minutePane.IsVisible = Seconds && Channel.IsEquity &&
        NeedsMinuteReference && _minuteChart.HasCandles && _minutePane.Width >= UiScale.SearchWidth;

    private void SyncEquitySamples()
    {
        if (_host.Resident is not { } resident || _host.PrivacyMasked) return;
        var key = Channel.CandleKey(_symbol, "1s");
        if (_samplingKey != key)
        {
            _samplingKey = key;
            _samples.Clear();
            _klineChart.SetCandles([]);
            ClearMinuteReference();
        }
        var bars = resident.SecondsFor(Channel, _symbol);
        int i = bars.Count;
        while (i > 0 && (_samples.Count == 0 || bars[i - 1].Ts >= _samples[^1].Ts)) i--;
        if (_samples.Count == 0)
        {
            _samples.AddRange(bars);
            _txtKlineSrc.Text = $"{Channel.Label} · {_interval} · " + SampleCoverage();
        }
        else for (; i < bars.Count; i++) RememberSecond(bars[i]);
        if (!_klineChart.HasCandles && _samples.Count > 0)
            _klineChart.SetCandles(ChartFeed.Group(_samples, KlineChartControl.IntervalToSeconds(_interval), false));
        UpdateMinuteVisibility();
    }

    private void LoadMinuteReference()
    {
        if (!NeedsMinuteReference || !DesktopCacheService.TryGetMemoryOnly(Channel.CandleKey(_symbol, "1m"),
                out var root, out _, TimeSpan.FromMinutes(5)) || !Channel.AcceptsCandles(root, _symbol, "1m")) return;
        ShowMinuteReference(root);
    }

    private void ShowMinuteReference(JsonElement root)
    {
        if (!NeedsMinuteReference) return;
        var history = root.GetObj("klines");
        if (history.ValueKind != JsonValueKind.Object) history = root;
        var bars = DesktopCacheService.ParseChart(history);
        if (bars.Count == 0) return;
        _minuteLabel.Text = Channel.HistoryLabel(history) + LocaleService.T(" · 1 分钟历史参考", " · 1m reference");
        _minuteChart.SetCandles(bars);
        UpdateMinuteVisibility();
    }

    private string SampleCoverage()
    {
        if (_samples.Count == 0) return Channel.IsEquity && Channel.Venue is "ibkr" or "moomoo"
            ? LocaleService.T("渠道未提供逐笔成交", "No trade feed")
            : LocaleService.T("等待成交", "Waiting for trades");
        long start = Math.Max(_samples[0].Ts, _samples[^1].Ts - 299);
        int count = _samples.Count(s => s.Ts >= start);
        return LocaleService.T("成交采样", "Sampled trades") + $" {count}/{_samples[^1].Ts - start + 1}s";
    }

    private void RememberTrade(long stamp, double price) =>
        RememberSecond(new CandleBar(stamp, price, price, price, price, 0) { SampleSession = "sample" });

    private void RememberSecond(CandleBar bar)
    {
        long stamp = bar.Ts;
        if (_samples.Count > 0 && _samples[^1].Ts > stamp) return;
        if (_samples.Count > 0 && _samples[^1].Ts == stamp)
        {
            var last = _samples[^1];
            var merged = last with { Close = bar.Close, High = Math.Max(bar.High, last.High), Low = Math.Min(bar.Low, last.Low) };
            if (merged == last) return;
            _samples[^1] = merged;
        }
        else
        {
            if (_samples.Count >= 4096) _samples.RemoveRange(0, 256);
            _samples.Add(bar);
        }
        if (Seconds) PushSecond(_samples[^1]);
    }
    private bool Seconds => _interval.EndsWith('s');
    private string SnapshotPeriod => Seconds ? "1m" : _interval;
    private bool SpotSeconds => Channel is { Venue: "binance", Product: "spot" };
    private int _fetchingSeconds = -1, _fetchingPage = -1;
    private long _nextPageAt;
    private bool _canExtendEquity;

    private static Button Tool(string title, string english) => new()
    {
        Content = LocaleService.T(title, english), Classes = { "ghost" },
        Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption,
    };

    private void BuildChartTools(WrapPanel row)
    {
        _secondPicker.Classes.Clear();
        _secondPicker.Classes.Add("seg");
        _secondPicker.Click += (_, _) => UiFactory.ShowActionFlyout(_secondPicker,
            new[] { "1s", "5s", "10s", "30s" }.Select(iv =>
                new ActionMenuItem(iv + (_interval == iv ? "   ✓" : ""), () => SwitchInterval(iv))).ToList());
        row.Children.Add(_secondPicker);
        var plots = UiFactory.MakeCombo([
            ("K 线图", "Candles"), ("美国线", "Bars"), ("空心 K 线", "Hollow"), ("成交量蜡烛", "Volume"),
            ("线形图", "Line"), ("带标记线", "Markers"), ("阶梯线", "Step"), ("面积图", "Area"),
            ("高低收区域", "Hlc"), ("基准线", "Baseline"), ("柱状图", "Columns"), ("高低图", "Range")
        ], UiScale.BrandIcon + UiScale.Large);
        plots.MinHeight = plots.Height = UiScale.Control;
        Avalonia.Automation.AutomationProperties.SetName(plots, LocaleService.T("图表类型", "Chart type"));
        plots.SelectionChanged += (_, _) =>
        {
            if (!Enum.TryParse<Plot>(UiFactory.GetComboTag(plots), out var style)) return;
            _klineChart.PlotStyle = style;
            _klineChart.InvalidateVisual();
        };
        row.Children.Add(plots);
        var studies = Tool("指标 ⌄", "Indicators ⌄");
        studies.Click += (_, _) => ShowStudies(studies);
        var history = Tool("历史", "History");
        history.Click += (_, _) => ShowHistory(history);
        var news = Tool("新闻", "News");
        news.Click += async (_, _) => await ShowNews(news, () => ChartFeed.NewsFrom(_symbol, !Channel.IsEquity, NewsOptions.NewsSource), ChartFeed.TranslateTitles);
        row.Children.Add(studies);
        row.Children.Add(history);
        row.Children.Add(news);
        _klineChart.Earlier += () => _ = EarlierAsync();
    }

    private void ShowStudies(Control anchor)
    {
        var chart = _klineChart;
        var list = new StackPanel { Spacing = UiScale.Unit, MinWidth = UiScale.Navigation };
        void Add(string title, bool on, Action<bool> apply)
        {
            var box = new CheckBox { Content = title, IsChecked = on };
            box.IsCheckedChanged += (_, _) => { apply(box.IsChecked == true); chart.InvalidateVisual(); };
            list.Children.Add(box);
        }
        void Extra(string title, Extras flag) => Add(title, chart.Studies.HasFlag(flag),
            on => chart.Studies = on ? chart.Studies | flag : chart.Studies & ~flag);
        Extra("MA 5", Extras.Ma5);
        Add("MA 20", chart.ShowMa20, on => chart.ShowMa20 = on);
        Extra("MA 60", Extras.Ma60);
        Add("EMA 50", chart.ShowEma50, on => chart.ShowEma50 = on);
        Extra("VWMA 20", Extras.Vwma20);
        Extra(LocaleService.T("唐奇安通道 20", "Donchian 20"), Extras.Channel);
        Add("BOLL 20", chart.ShowBoll, on => chart.ShowBoll = on);
        Add("MACD 12, 26, 9", chart.ShowMacd, on => chart.ShowMacd = on);
        Add("RSI 14", chart.ShowRsi, on => chart.ShowRsi = on);
        new Flyout { VerticalOffset = UiScale.Unit, Content = list }.ShowAt(anchor);
    }

    private void PushSecond(CandleBar bar)
    {
        long width = KlineChartControl.IntervalToSeconds(_interval);
        if (width is < 1 or >= 60 || bar.Ts < _klineChart.LastTime) return;
        long bucket = bar.Ts - bar.Ts % width;
        if (SpotSeconds)
        {
            if (_secondBars.Count > 0 && _secondBars[^1].Ts < bucket) _secondBars.Clear();
            if (_secondBars.Count > 0 && bar.Ts < _secondBars[^1].Ts) return;
            if (_secondBars.Count > 0 && bar.Ts == _secondBars[^1].Ts) _secondBars[^1] = bar;
            else _secondBars.Add(bar);
            bar = ChartFeed.Group(_secondBars, width, false)[0] with
                { SampleSession = _secondBars.Count == bar.Ts - bucket + 1 ? "" : "sample" };
        }
        else if (_klineChart.Tail is { } prior && prior.Ts == bucket)
            bar = prior with { Close = bar.Close, High = Math.Max(prior.High, bar.High), Low = Math.Min(prior.Low, bar.Low) };
        if (!_klineChart.HasCandles) _klineChart.SetCandles([bar with { Ts = bucket }]);
        else _klineChart.UpdateLastBar(bar with { Ts = bucket });
        _txtKlineSrc.Text = $"{Channel.Label} · {_interval} · " +
            (bar.Sampled ? SampleCoverage() : $"{_klineChart.BarCount}");
    }

    private async Task LoadSecondsAsync()
    {
        _lastKlineSyncUtc = DateTime.UtcNow;
        if (_fetchingSeconds == _klineSeq) return;
        _klineChart.SetLoading(false);
        _klineChart.IntervalLabel = _interval;
        if (!SpotSeconds)
        {
            if (Channel.IsEquity)
            {
                SyncEquitySamples();
                LoadMinuteReference();
            }
            _txtKlineSrc.Text = $"{Channel.Label} · {_interval} · " + SampleCoverage();
            if (!_klineChart.HasCandles && _samples.Count > 0)
                _klineChart.SetCandles(ChartFeed.Group(_samples, KlineChartControl.IntervalToSeconds(_interval), false)
                    .Select(b => b with { SampleSession = "sample" }).ToList());
            ReplayLatestTrade();
            return;
        }
        if (!_host.PublicStreamsEnabled) return;
        int version = _fetchingSeconds = _klineSeq;
        try
        {
            var bars = await ChartFeed.Binance(_symbol, _interval, DateTimeOffset.UtcNow.ToUnixTimeSeconds());
            if (_klineSeq != version || !_host.PublicStreamsEnabled || bars.Count == 0) return;
            if (_klineChart.BarCount < 3 && bars.Count > 3)
            {
                foreach (var live in _klineChart.After(bars[^1].Ts)) bars.Add(live);
                _klineChart.SetCandles(bars);
            }
            else if (bars[^1].Ts < _klineChart.FirstTime) _klineChart.Prepend(bars);
            else _klineChart.MergeSyncedCandles(bars);
            _txtKlineSrc.Text = $"{Channel.Label} · {_interval} · {_klineChart.BarCount}";
        }
        catch
        {
            if (_klineSeq == version) _txtKlineSrc.Text = LocaleService.T("秒线回补失败", "Seconds unavailable");
        }
        finally { if (_fetchingSeconds == version) _fetchingSeconds = -1; }
    }

    private async Task<List<CandleBar>> PageAsync(long before)
    {
        if (!_host.PublicStreamsEnabled || before <= 1640995200) return [];
        if (SpotSeconds) return await ChartFeed.Binance(_symbol, _interval, before);
        if (Seconds) return ChartFeed.Group(_samples.Where(b => b.Ts < before),
            KlineChartControl.IntervalToSeconds(_interval), false);
        var feed = Channel with { Explicit = true };
        string symbol = _symbol, iv = _interval;
        var r = await _host.Api.GetAsync(feed.CandleUrl(symbol, iv) + $"&before={before}", suppressAuthEvent:true, timeoutSec:15);
        var history = r.Data.GetObj("klines");
        if (!r.Ok || history.GetNum("before") != before || !feed.AcceptsCandles(r.Data, symbol, iv)) return [];
        return DesktopCacheService.ParseChart(history);
    }

    private async Task EarlierAsync()
    {
        if (_fetchingPage == _klineSeq || Environment.TickCount64 < _nextPageAt) return;
        int version = _fetchingPage = _klineSeq;
        try
        {
            if (Channel.IsEquity && !_canExtendEquity) return;
            long end = _klineChart.FirstTime;
            var bars = await PageAsync(end);
            if (version != _klineSeq || !_host.PublicStreamsEnabled || end != _klineChart.FirstTime) return;
            if (bars.Count == 0) { _nextPageAt = Environment.TickCount64 + 10000; return; }
            _klineChart.Prepend(bars);
            _txtKlineSrc.Text = $"{Channel.Label} · {_interval} · {_klineChart.BarCount}";
        }
        catch { _nextPageAt = Environment.TickCount64 + 5000; }
        finally { if (_fetchingPage == version) _fetchingPage = -1; }
    }

    private Flyout ShowHistory(Control anchor)
    {
        const string format = "yyyy-MM-dd HH:mm:ss";
        var date = UiFactory.MakeInput(format, UiScale.Navigation, mono: true);
        var label = LocaleService.T("截止时间", "Until") + " · " + DisplayClock.Label;
        Avalonia.Automation.AutomationProperties.SetName(date, label);
        var load = Tool("查看", "Load");
        UiFactory.SetExclusiveClass(load, "primary", "ghost", true);
        var status = new TextBlock { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
        var past = new KlineChartControl { Height = UiScale.SearchWidth, IsVisible = false, IntervalLabel = _interval,
            IsLightTheme = !NativeWindowChrome.IsCurrentThemeDark, PlotStyle = _klineChart.PlotStyle, ShowMacd = false };
        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap, Children = { date, load } };
        date.Width = double.NaN;
        date.HorizontalAlignment = HorizontalAlignment.Stretch;
        Grid.SetColumn(load, 1);
        var quick = new WrapPanel();
        string title = $"{_symbol} · {Channel.Label} · {_interval}";
        var body = new StackPanel { Margin = new Thickness(UiScale.Section, UiScale.Inset), Width = UiScale.Expanded / 2, Spacing = UiScale.Gap,
            Children = {
                new TextBlock { Text = title, FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold },
                quick, new TextBlock { Text = label, Classes = { "muted" } }, row, status, past
            } };
        var fly = new Flyout { VerticalOffset = UiScale.Unit, FlyoutPresenterClasses = { "news" },
            Content = new ScrollViewer { HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Content = body } };
        int version = _klineSeq;
        string key = Channel.CandleKey(_symbol, _interval);
        bool local = Seconds && !SpotSeconds;
        string Stamp(long ts) => DateTimeOffset.FromUnixTimeSeconds(ts).AtDisplayZone().ToString(format, System.Globalization.CultureInfo.InvariantCulture);
        string Latest(int minutes) => Stamp(DateTimeOffset.UtcNow.AddMinutes(-minutes).ToUnixTimeSeconds());
        date.Text = Latest(0);
        status.Text = local ? LocaleService.T("仅含本次会话采集的成交", "Session samples only") : "";
        status.IsVisible = local;
        foreach (var (text, minutes) in new[] { (LocaleService.T("最新", "Latest"), 0), (LocaleService.T("15 分钟前", "15m ago"), 15),
            (LocaleService.T("1 小时前", "1h ago"), 60), (LocaleService.T("前一天", "1d ago"), 1440) })
        {
            var button = Tool(text, text);
            button.Click += async (_, _) => { if (load.IsEnabled) { date.Text = Latest(minutes); await Query(); } };
            quick.Children.Add(button);
        }
        if (local && Channel.IsEquity)
        {
            var csv = Tool("查看 TradingView 秒线文件", "View TradingView CSV");
            body.Children.Add(csv);
            csv.Click += async (_, _) =>
            {
                if (TopLevel.GetTopLevel(anchor) is not { } top || _host.PrivacyMasked || !csv.IsEnabled) return;
                csv.IsEnabled = false;
                fly.Hide();
                try
                {
                    var files = await top.StorageProvider.OpenFilePickerAsync(new Avalonia.Platform.Storage.FilePickerOpenOptions
                    {
                        Title = $"TradingView · {_interval}", AllowMultiple = false,
                        FileTypeFilter = [new Avalonia.Platform.Storage.FilePickerFileType("CSV") { Patterns = ["*.csv"] }]
                    });
                    if (files.Count != 1) return;
                    using var file = files[0];
                    await using var stream = await file.OpenReadAsync();
                    if (!stream.CanSeek || stream.Length > 8 * 1024 * 1024) throw new System.IO.InvalidDataException();
                    using var reader = new System.IO.StreamReader(stream);
                    var text = await reader.ReadToEndAsync();
                    long width = KlineChartControl.IntervalToSeconds(_interval);
                    var bars = await Task.Run(() => ChartFeed.ReadSecondCsv(text, width));
                    if (version != _klineSeq || _host.PrivacyMasked || TopLevel.GetTopLevel(anchor) != top) return;
                    var chart = new KlineChartControl { Height = UiScale.SearchWidth, IntervalLabel = _interval,
                        IsLightTheme = !NativeWindowChrome.IsCurrentThemeDark, ShowMacd = false };
                    chart.SetCandles(bars);
                    new Flyout { FlyoutPresenterClasses = { "news" }, Content = new StackPanel
                    {
                        Margin = new Thickness(UiScale.Section), Width = UiScale.Expanded / 2, Spacing = UiScale.Gap,
                        Children = {
                            new TextBlock { Text = file.Name, Tag = "keep_locale", TextTrimming = TextTrimming.CharacterEllipsis },
                            new TextBlock { Text = LocaleService.T("本地只读", "Local preview") + $" · {_interval} · {bars.Count} · {Stamp(bars[^1].Ts)}", Classes = { "muted" } },
                            chart
                        }
                    }}.ShowAt(anchor);
                }
                catch (Exception)
                {
                    _host.Notify(LocaleService.T("请选择同周期的标准秒线文件，最多 5 万根、8 MB。", "Select matching second bars, up to 50,000 rows and 8 MB."), true);
                }
                finally { csv.IsEnabled = true; }
            };
        }
        async Task Query()
        {
            if (!load.IsEnabled) return;
            status.IsVisible = true;
            past.IsVisible = false;
            if (DisplayClock.FromDisplay(date.Text) is not { } until || until > DateTimeOffset.UtcNow || until.ToUnixTimeSeconds() <= 1640995200)
            { status.Text = LocaleService.T("请输入有效且无歧义的过去时间（2022 年起）", "Enter an unambiguous past time since 2022"); return; }
            if (version != _klineSeq || key != Channel.CandleKey(_symbol, _interval)) { fly.Hide(); return; }
            load.IsEnabled = false;
            status.Text = LocaleService.T("正在加载…", "Loading…");
            try
            {
                var bars = await PageAsync(until.ToUnixTimeSeconds());
                if (!fly.IsOpen || version != _klineSeq || !_host.PublicStreamsEnabled || key != Channel.CandleKey(_symbol, _interval)) { fly.Hide(); return; }
                if (bars.Count == 0)
                {
                    status.Text = local ? LocaleService.T("此时间之前没有成交采样，可切换到分钟线查看历史。", "No earlier samples. Select minutes for history.")
                        : LocaleService.T("此时段无可用历史", "No history available");
                    return;
                }
                past.SetCandles(bars);
                past.IsVisible = true;
                long missing = local ? (bars[^1].Ts - bars[0].Ts) / KlineChartControl.IntervalToSeconds(_interval) + 1 - bars.Count : 0;
                status.Text = (local ? LocaleService.T($"采样 {bars.Count} 根 · 空缺 {missing} 根", $"{bars.Count} sampled · {missing} missing") : $"{bars.Count}")
                    + $" · {Stamp(bars[0].Ts)} — {Stamp(bars[^1].Ts)}";
            }
            catch { status.Text = LocaleService.T("历史请求失败", "History unavailable"); }
            finally { load.IsEnabled = true; }
        }
        load.Click += async (_, _) => await Query();
        date.KeyDown += async (_, e) => { if (e.Key == Avalonia.Input.Key.Enter) { e.Handled = true; await Query(); } };
        fly.ShowAt(anchor);
        if (local && _samples.Count > 0) _ = Query();
        return fly;
    }

    private async Task<JsonElement> AskForJson(string prompt, JsonValueKind kind)
    {
        if (!_host.PublicStreamsEnabled || _host.PrivacyMasked || prompt.Length > 4000) return default;
        try
        {
            var reply = await _host.Api.PostAsync("/api/copilot/chat", new { prompt }, suppressAuthEvent: true, timeoutSec: 90);
            if (!reply.Ok || !reply.Data.GetBool("ok")) return default;
            string text = reply.Data.GetStr("reply").Trim();
            if (text.StartsWith("```") && text.EndsWith("```") && text.IndexOf('\n') is int start && start > 0 && start < text.Length - 4)
                text = text[(start + 1)..^3];
            using var doc = JsonDocument.Parse(text);
            return doc.RootElement.ValueKind == kind ? doc.RootElement.Clone() : default;
        }
        catch (JsonException) { return default; }
    }

    private MainWindow.LocalOptions NewsOptions => (_host.OwnerWindow as MainWindow)?.Options ?? new();
    private Func<string[], string, Task<string[]>> _microsoftTitles = ChartFeed.MicrosoftTitles;

    private async Task<Flyout> ShowNews(Control anchor, Func<Task<byte[]>> fetch, Func<string[], string, Task<string[]>> translateBatch)
    {
        var title = new TextBlock { Text = $"{_symbol} · " + LocaleService.T("新闻", "News"), FontSize = UiScale.Heading };
        var list = new StackPanel { Spacing = UiScale.Gap };
        var state = new TextBlock { Text = LocaleService.T("加载中…", "Loading…"), Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
        var translate = Tool("翻译标题", "Translate headlines");
        translate.IsVisible = false;
        var provider = NewsOptions.Translation;
        string providers = provider switch { "microsoft" => "Microsoft", "google" => "Google", _ => "Google → Microsoft" };
        ToolTip.SetTip(translate, LocaleService.T("仅发送公开标题 · ", "Public headlines only · ") + providers);
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Children = { title, translate } };
        Grid.SetColumn(translate, 1);
        var inset = new Thickness(UiScale.Section, 0);
        header.Margin = state.Margin = inset;
        var credit = new StackPanel { Margin = inset, Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, IsVisible = false };
        string color = anchor.ActualThemeVariant == Avalonia.Styling.ThemeVariant.Dark ? "white" : "color";
        using var asset = Avalonia.Platform.AssetLoader.Open(new Uri($"avares://PrismQuant/Assets/google-{color}.png"));
        var badge = new Avalonia.Media.Imaging.Bitmap(asset);
        credit.Children.Add(new Image { Source = badge, Height = badge.PixelSize.Height / 2d, VerticalAlignment = VerticalAlignment.Center });
        var microsoft = new TextBlock { Text = "Microsoft Translator", VerticalAlignment = VerticalAlignment.Center, FontSize = UiScale.Caption, IsVisible = false };
        credit.Children.Add(microsoft);
        credit.Children.Add(new TextBlock { Text = LocaleService.T("机器翻译 · 版权归原发布者", "Machine translation · © original publisher"),
            FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        var fly = new Flyout { VerticalOffset = UiScale.Unit, FlyoutPresenterClasses = { "news" }, Content = new StackPanel { Margin = new Thickness(0, UiScale.Inset), Width = UiScale.Expanded/2 + 2 * UiScale.Section, Spacing = UiScale.Inset,
            Children = { header, state, new ScrollViewer { Content = list, MaxHeight = UiScale.Expanded/2 }, credit } } };
        fly.Closed += (_, _) => badge.Dispose();
        fly.ShowAt(anchor);
        if (!_host.PublicStreamsEnabled || _host.PrivacyMasked) { state.Text = LocaleService.T("新闻已暂停", "News paused"); return fly; }
        int version = _klineSeq;
        try
        {
            var news = ChartFeed.ParseNews(await fetch());
            if (!fly.IsOpen || version != _klineSeq || !_host.PublicStreamsEnabled || _host.PrivacyMasked) { fly.Hide(); return fly; }
            state.Text = LocaleService.T("未找到相关新闻", "No recent news");
            state.IsVisible = news.Count == 0;
            var headlines = new List<TextBlock>();
            translate.IsVisible = news.Count > 0 && provider != "off";
            bool usedGoogle = false, usedMicrosoft = false;
            var language = NewsOptions.NewsLanguage;
            if (language == "ui") language = LocaleService.IsEnglish ? "zh-CN" : LocaleService.CurrentLanguage;
            bool Current() => fly.IsOpen && version == _klineSeq && !_host.PrivacyMasked && _host.PublicStreamsEnabled
                && provider == NewsOptions.Translation;
            var translated = new List<string>();
            bool showingTranslation = false;
            translate.Click += async (_, _) =>
            {
                if (!translate.IsEnabled || _host.PrivacyMasked || !_host.PublicStreamsEnabled) return;
                translate.IsEnabled = false;
                state.IsVisible = false;
                try
                {
                    while (translated.Count < news.Count)
                    {
                        state.Text = LocaleService.T("正在翻译…", "Translating…");
                        state.IsVisible = true;
                        var batch = news.Skip(translated.Count).Take(6).Select(n => n.Title).ToArray();
                        if (!Current()) return;
                        async Task<string[]> Translate(bool useMicrosoft)
                        {
                            var result = await (useMicrosoft ? _microsoftTitles : translateBatch)(batch, language);
                            if (result.Length != batch.Length || result.Any(t => string.IsNullOrWhiteSpace(t) || t.Length > 800))
                                throw new System.IO.InvalidDataException();
                            usedMicrosoft |= useMicrosoft;
                            usedGoogle |= !useMicrosoft;
                            return result;
                        }
                        string[] lines;
                        try { lines = await Translate(provider == "microsoft"); }
                        catch (Exception) when (provider == "auto" && Current()) { lines = await Translate(true); }
                        if (!Current()) return;
                        translated.AddRange(lines);
                    }
                    credit.Children[0].IsVisible = usedGoogle;
                    microsoft.IsVisible = usedMicrosoft;
                    credit.IsVisible = showingTranslation = !showingTranslation;
                    for (int i = 0; i < news.Count; i++)
                        headlines[i].Text = showingTranslation ? translated[i] : news[i].Title;
                    translate.Content = showingTranslation ? LocaleService.T("显示原文", "Original") : LocaleService.T("翻译标题", "Translate headlines");
                    state.IsVisible = false;
                }
                catch (Exception ex)
                {
                    state.Text = ex is ChartFeed.MissingTranslatorKey
                        ? LocaleService.T("微软翻译未配置，请查看设置中的新闻与翻译。已保留原文。", "Set up Microsoft Translator in News & translation. Originals retained.")
                        : LocaleService.T("翻译暂不可用，已保留原文。", "Translation unavailable. Originals retained.");
                    state.IsVisible = true;
                }
                finally { translate.IsEnabled = true; }
            };
            foreach (var item in news)
            {
                var headline = new TextBlock { Text = item.Title, TextWrapping = TextWrapping.Wrap, Tag = "keep_locale" };
                headlines.Add(headline);
                var read = new Button { HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch,
                    Classes = { "ghost" }, Padding = new Thickness(UiScale.Section, UiScale.Unit, UiScale.Group, UiScale.Unit), Content = new StackPanel { Spacing = UiScale.Unit, Children = {
                        headline,
                        new TextBlock { Text = $"{item.Publisher}   ·   {item.Published.AtDisplayZone():MM-dd HH:mm}   ↗", Classes = { "muted" }, Tag = "keep_locale" }
                    } } };
                ToolTip.SetTip(read, LocaleService.T("在浏览器中打开原文", "Open article in browser"));
                read.Click += (_, _) =>
                {
                    if (!Uri.TryCreate(item.Url, UriKind.Absolute, out var link) || link.Scheme is not ("https" or "http")
                        || link.UserInfo.Length > 0 || string.IsNullOrEmpty(link.Host)) return;
                    try
                    {
                        SettingsView.LaunchWebPage(this, link);
                        return;
                    }
                    catch (Exception) { }
                    _host.Toast(LocaleService.T("无法打开浏览器，请检查默认浏览器设置", "Could not open default browser"), "warn");
                };
                list.Children.Add(read);
            }
        }
        catch { state.Text = LocaleService.T("新闻源暂不可用", "News unavailable"); }
        return fly;
    }
}
