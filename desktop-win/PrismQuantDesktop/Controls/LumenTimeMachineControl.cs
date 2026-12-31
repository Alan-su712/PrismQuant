using System.Diagnostics;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

public sealed class LumenTimeMachineControl : UserControl, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly ComboBox _cmbMarket;
    private readonly TextBox _txtSymbol;
    private readonly ComboBox _cmbInterval;
    private readonly Button _btnPlay;
    private readonly Slider _timelineSlider;
    private readonly MarketChannelPicker _source;
    private readonly TextBlock _txtHud = new() { FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtRegime = new() { FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtStats = new() { FontSize = UiScale.Caption, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly KlineChartControl _kline = new() { ShowMa20 = true, ShowEma50 = true, ShowMacd = true, ShowRsi = false };
    private readonly LineChartControl _eqChart = new() { EmptyText = "载入历史后查看示例策略净值" };
    private readonly Dictionary<int, Button> _speedBtns = new();

    private readonly DispatcherTimer _playTimer = new() { Interval = TimeSpan.FromMilliseconds(25) };
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly Stopwatch _clock = new();
    private readonly List<bool> _positions = [];
    private int _start, _revision;
    private bool _disposed, _loading;
    private string _sourceName = "";
    private string Market => UiFactory.GetComboTag(_cmbMarket, "tradfi");
    private List<CandleBar> _allBars = [];
    private List<double> _simEq = [];
    private List<string> _simLabels = [];
    private int _cursor;
    private int _speed = 1;
    private bool _playing;
    private bool _suppressSlider;

    public LumenTimeMachineControl(WorkstationHost host)
    {
        _host = host;

        _cmbMarket = UiFactory.MakeCombo([("美股", "tradfi"), ("加密", "crypto")], 84, 0);
        _source = new MarketChannelPicker(host, Market);
        _txtSymbol = UiFactory.MakeSearch("标的代码", 136);
        _txtSymbol.Text = "NVDA";
        _cmbInterval = UiFactory.MakeCombo([("日线", "1d"), ("1 小时", "1h"), ("15 分钟", "15m")], 98, 1);

        var bLoad = new Button { Content = "载入历史", Classes = { "primary" }, Padding = new Thickness(12, 5) };
        bLoad.Click += async (_, _) => await LoadHistoryAsync();
        var bReset = new Button { Content = "起点", Classes = { "ghost" } };
        bReset.Click += (_, _) => { StopPlay(); SetFrame(1); };
        var bPrev = new Button { Content = "上一根", Classes = { "ghost" } };
        bPrev.Click += (_, _) => { StopPlay(); SetFrame(_cursor - 1); };
        _btnPlay = new Button { Content = "播放", Classes = { "seg-active" }, MinWidth = 62 };
        _btnPlay.Click += (_, _) => TogglePlay();
        var bNext = new Button { Content = "下一根", Classes = { "ghost" } };
        bNext.Click += (_, _) => { StopPlay(); SetFrame(_cursor + 1); };

        var speedSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        foreach (int sp in new[] { 1, 5, 20 })
        {
            int cap = sp;
            var sb = new Button { Content = $"{sp}×", Classes = { sp == _speed ? "seg-active" : "seg" }, Padding = new Thickness(7, 2.5), FontSize = UiScale.Caption };
            sb.Click += (_, _) => SetSpeed(cap);
            _speedBtns[sp] = sb;
            speedSp.Children.Add(sb);
        }

        var tools = new WrapPanel { Margin = new Thickness(10, 4, 8, 0) };
        foreach (Control c in new Control[] { _cmbMarket, _source, _txtSymbol, _cmbInterval, bLoad, bReset, bPrev, _btnPlay, bNext, speedSp })
        {
            c.Margin = new Thickness(0, 0, 5, 4);
            tools.Children.Add(c);
        }

        _timelineSlider = new Slider { Minimum = 1, Maximum = 2, Value = 1, IsEnabled = false, Margin = new Thickness(10, 0) };
        _timelineSlider.PropertyChanged += (_, e) =>
        {
            if (_suppressSlider || e.Property != Slider.ValueProperty || _allBars.Count == 0) return;
            StopPlay();
            SetFrame((int)Math.Round(_timelineSlider.Value));
        };
        var price = UiFactory.BentoPane("历史行情", _txtHud, _kline);
        var summary = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Section, Children = { _txtRegime, _txtStats },
        };
        var equity = UiFactory.BentoPane("示例净值", summary, _eqChart);
        var note = new TextBlock
        {
            Text = "仅回放已完成的周期。满 50 根后，MA20 高于 EMA50 持有多头，否则空仓。次根开盘成交，每次买卖扣 0.04%，不会下单。",
            FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(12, 3, 10, 6),
        };
        var root = new Grid { RowDefinitions = { new RowDefinition(GridLength.Auto), UiFactory.RowStar(2, 168), new RowDefinition(GridLength.Auto),
            UiFactory.RowStar(1, 110), new RowDefinition(GridLength.Auto) } };
        foreach (var c in new Control[] { tools, price, _timelineSlider, equity, note })
        {
            Grid.SetRow(c, root.Children.Count);
            root.Children.Add(c);
        }
        Content = root;

        _cmbMarket.SelectionChanged += (_, _) =>
        {
            _source.Sync(Market);
            _txtSymbol.Text = Market == "crypto" ? "BTCUSDT" : "NVDA";
            Clear();
        };
        _txtSymbol.TextChanging += (_, _) => Clear();
        _txtSymbol.KeyDown += async (_, e) =>
        {
            if (e.Key != Avalonia.Input.Key.Enter) return;
            e.Handled = true;
            await LoadHistoryAsync();
        };
        _cmbInterval.SelectionChanged += (_, _) => Clear();
        _host.ChannelChanged += SourceChanged;
        _playTimer.Tick += (_, _) =>
        {
            if (!_playing || !IsEffectivelyVisible || _session != DesktopCacheService.SessionVersion) { StopPlay(); return; }
            int next = _start + (int)(_clock.Elapsed.TotalMilliseconds * _speed / 160);
            if (next > _cursor) SetFrame(next);
            if (_cursor >= _allBars.Count) StopPlay();
        };
        DetachedFromVisualTree += (_, _) => Deactivate();
        Clear();
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _kline.IsGlassBackdrop = isGlass;
        _kline.IsLightTheme = isLight;
        _eqChart.IsGlassBackdrop = isGlass;
        _eqChart.IsLightTheme = isLight;
    }

    private void SourceChanged(string market)
    {
        if (market != Market) return;
        _source.Sync(market);
        Clear();
        if (IsEffectivelyVisible) _ = LoadHistoryAsync();
    }

    internal void Deactivate()
    {
        StopPlay();
        if (_loading) Clear();
    }

    public void Dispose()
    {
        _disposed = true;
        _host.ChannelChanged -= SourceChanged;
        Deactivate();
    }

    private void SetSpeed(int speed)
    {
        _speed = speed;
        foreach (var (k, b) in _speedBtns) UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == speed);
        _start = _cursor;
        if (_playing) _clock.Restart();
    }

    private void TogglePlay()
    {
        if (_playing) { StopPlay(); return; }
        if (_loading || _disposed || _session != DesktopCacheService.SessionVersion) return;
        if (_allBars.Count == 0) { _ = LoadHistoryAsync(autoPlay: true); return; }
        if (_cursor >= _allBars.Count) SetFrame(1);
        _playing = true;
        _btnPlay.Content = "暂停";
        _start = _cursor;
        _clock.Restart();
        _playTimer.Start();
    }

    private void StopPlay()
    {
        _playing = false;
        _clock.Stop();
        _playTimer.Stop();
        _btnPlay.Content = "播放";
    }

    private void Clear()
    {
        ++_revision;
        StopPlay();
        _loading = false;
        _cursor = 0;
        _allBars = [];
        _simEq.Clear();
        _positions.Clear();
        _simLabels.Clear();
        _timelineSlider.IsEnabled = false;
        _timelineSlider.Value = 1;
        _txtHud.Text = "输入标的并载入历史";
        _txtRegime.Text = _txtStats.Text = "";
        _kline.SetCandles([]);
        _eqChart.SetData([]);
    }

    internal Task ResumeAsync(bool force) =>
        force || (!_loading && _allBars.Count == 0) ? LoadHistoryAsync() : Task.CompletedTask;

    public async Task LoadHistoryAsync(bool autoPlay = false)
    {
        if (_disposed || _session != DesktopCacheService.SessionVersion) return;
        Clear();
        string symbol = _txtSymbol.Text?.Trim().ToUpperInvariant() ?? "";
        if (symbol.Length == 0) return;
        int revision = _revision;
        var feed = _host.Channel(Market);
        string iv = UiFactory.GetComboTag(_cmbInterval, "1h");
        _loading = true;
        _txtHud.Text = $"{feed.Label}   {symbol}";
        _kline.SetLoading(true, "载入历史行情…");
        var history = await ResearchHistory.LoadAsync(_host, feed, symbol, iv, 1000, true);
        if (_disposed || _session != DesktopCacheService.SessionVersion || revision != _revision) return;
        _loading = false;
        _kline.SetLoading(false);
        if (history == null || history.Bars.Count < 25)
        {
            _txtHud.Text = history == null ? $"{feed.Label}   {symbol} 暂无可核实的历史行情"
                : $"仅有 {history.Bars.Count} 根完整数据，回放至少需 25 根";
            return;
        }

        _sourceName = $"{history.Source}   {symbol}";
        _allBars = history.Bars;
        _kline.IntervalLabel = iv;
        PrecomputeReplayEquity();
        _timelineSlider.Maximum = _allBars.Count;
        _timelineSlider.IsEnabled = true;
        SetFrame(Math.Min(50, _allBars.Count / 2));
        if (autoPlay && IsEffectivelyVisible) TogglePlay();
    }

    private void PrecomputeReplayEquity()
    {
        double eq = 10000, sum20 = 0, ema50 = _allBars[0].Close;
        bool holding = false, next = false;
        for (int i = 0; i < _allBars.Count; i++)
        {
            var bar = _allBars[i];
            // 开盘前的跳空只计入上一根持仓，收盘信号延至下一根开盘处理。
            if (holding) eq *= bar.Open / _allBars[i - 1].Close;
            if (holding != next) eq *= .9996;
            holding = next;
            if (holding) eq *= bar.Close / bar.Open;
            _positions.Add(holding);
            _simEq.Add(eq);
            _simLabels.Add(KlineChartControl.FmtTsFull(bar.Ts, _kline.IntervalLabel));

            sum20 += bar.Close;
            if (i >= 20) sum20 -= _allBars[i - 20].Close;
            ema50 += (bar.Close - ema50) * (2.0 / 51.0);
            next = i >= 49 && sum20 / 20 > ema50;
        }
    }

    private void SetFrame(int frame)
    {
        if (_allBars.Count == 0) return;
        _cursor = Math.Clamp(frame, 1, _allBars.Count);
        _suppressSlider = true;
        _timelineSlider.Value = _cursor;
        _suppressSlider = false;

        _kline.SetCandles(_allBars.GetRange(0, _cursor));
        var equity = _simEq.GetRange(0, _cursor);
        var labels = _simLabels.GetRange(0, _cursor);
        double current = equity[^1], drawdown = (1 - current / equity.Max()) * 100;
        double change = current / 100 - 100;
        _eqChart.SetData([new ChartSeries("示例净值", Color.Parse("#4285E8"), equity, FillArea: true)], labels);
        _txtHud.Text = $"{_sourceName}     {labels[^1]}     {_cursor} / {_allBars.Count}";
        _txtRegime.Text = _cursor < 50 ? $"均线预热 {_cursor} / 50" : _positions[_cursor - 1] ? "持有多头" : "空仓";
        _txtStats.Text = $"收益 {change:+0.00;-0.00;0.00}%     当前回撤 {drawdown:F2}%     净值 {current:N2} {(Market == "crypto" ? "计价币" : "美元")}";
    }
}
