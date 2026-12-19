using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// Lumen Time-Machine · 60fps 策略逐帧复盘影院：
/// - 载入任意美股/加密真实历史 K 线，支持 1× / 5× / 20× 倍速播放、暂停、单根步进与时间轴拖拽
/// - 同步动态推演 K 线走势、双均线趋势信号、当前体制与累计策略模拟净值曲线
/// </summary>
public sealed class LumenTimeMachineControl : UserControl
{
    private readonly WorkstationHost _host;
    private readonly ComboBox _cmbMarket;
    private readonly TextBox _txtSymbol;
    private readonly ComboBox _cmbInterval;
    private readonly Button _btnPlay;
    private readonly Slider _timelineSlider;
    private readonly TextBlock _txtHud = new() { Text = "点击「载入历史」开启逐帧复盘影院", FontSize = 11.5, Classes = { "mono", "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtRegime = new() { Text = "体制：--", FontSize = 11.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtStats = new() { Text = "累计收益 -- · 最大回撤 -- · 交易 0 笔", FontSize = 11.5, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly KlineChartControl _kline = new() { ShowMa20 = true, ShowEma50 = true, ShowMacd = true, ShowRsi = false };
    private readonly LineChartControl _eqChart = new() { EmptyText = "播放后同步推进策略逐帧净值轨迹" };
    private readonly Dictionary<int, Button> _speedBtns = new();

    private readonly DispatcherTimer _playTimer = new() { Interval = TimeSpan.FromMilliseconds(160) };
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

        _cmbMarket = UiFactory.MakeCombo([("美股 TradFi", "tradfi"), ("加密永续 Crypto", "crypto")], 136, 0);
        _txtSymbol = UiFactory.MakeInput("NVDA / BTCUSDT", 112, mono: true);
        _txtSymbol.Text = "NVDA";
        _cmbInterval = UiFactory.MakeCombo([("1d 日线", "1d"), ("1h 小时", "1h"), ("15m 分钟", "15m")], 96, 1);

        var bLoad = new Button { Content = "载入历史", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = 11.5 };
        bLoad.Click += async (_, _) => await LoadHistoryAsync();

        var bReset = new Button { Content = "⏮", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 12 };
        bReset.Click += (_, _) => { StopPlay(); SetFrame(Math.Min(30, _allBars.Count)); };
        var bPrev = new Button { Content = "◀", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
        bPrev.Click += (_, _) => { StopPlay(); SetFrame(_cursor - 1); };
        _btnPlay = new Button { Content = "▶ 播放", Classes = { "success" }, Padding = new Thickness(12, 4), FontSize = 11.5, MinWidth = 74 };
        _btnPlay.Click += (_, _) => TogglePlay();
        var bNext = new Button { Content = "▶", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
        bNext.Click += (_, _) => { StopPlay(); SetFrame(_cursor + 1); };

        var speedSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 3, VerticalAlignment = VerticalAlignment.Center };
        foreach (int sp in new[] { 1, 5, 20 })
        {
            int cap = sp;
            var sb = new Button { Content = $"{sp}×", Classes = { sp == _speed ? "seg-active" : "seg" }, Padding = new Thickness(7, 2.5), FontSize = 11 };
            sb.Click += (_, _) => SetSpeed(cap);
            _speedBtns[sp] = sb;
            speedSp.Children.Add(sb);
        }

        var topSp = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (Control c in new Control[] { _cmbMarket, _txtSymbol, _cmbInterval, bLoad, bReset, bPrev, _btnPlay, bNext, speedSp })
        {
            c.Margin = new Thickness(0, 0, 6, 2);
            topSp.Children.Add(c);
        }

        var hudBar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = 12, Margin = new Thickness(10, 4, 10, 4) };
        Grid.SetColumn(_txtHud, 0); Grid.SetColumn(_txtRegime, 1); Grid.SetColumn(_txtStats, 2);
        hudBar.Children.Add(_txtHud); hudBar.Children.Add(_txtRegime); hudBar.Children.Add(_txtStats);

        _timelineSlider = new Slider { Minimum = 20, Maximum = 240, Value = 20, Margin = new Thickness(12, 0, 12, 4) };
        _timelineSlider.PropertyChanged += (_, e) =>
        {
            if (!_suppressSlider && e.Property == Slider.ValueProperty && _allBars.Count > 20)
                SetFrame((int)Math.Round(_timelineSlider.Value));
        };

        var topCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(10, 7), Margin = new Thickness(10, 8, 10, 6), Child = topSp };
        var scrubberStack = new StackPanel();
        scrubberStack.Children.Add(hudBar);
        scrubberStack.Children.Add(_timelineSlider);
        var scrubCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(4, 3), Margin = new Thickness(10, 0, 10, 8), Child = scrubberStack };

        var chartsGrid = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.55, 280), UiFactory.RowFixed(8), UiFactory.RowStar(0.85, 165) },
            Margin = new Thickness(10, 0, 10, 10),
        };
        var pK = UiFactory.BentoPane("Lumen Time-Machine · 逐帧 K 线与 MA20/EMA50/MACD 回放", null, _kline);
        var pE = UiFactory.BentoPane("同步策略净值与最大回撤演进轨迹", null, _eqChart);
        var spH = UiFactory.BentoSplitRow();
        Grid.SetRow(pK, 0); Grid.SetRow(spH, 1); Grid.SetRow(pE, 2);
        chartsGrid.Children.Add(pK); chartsGrid.Children.Add(spH); chartsGrid.Children.Add(pE);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*") };
        Grid.SetRow(topCard, 0); Grid.SetRow(scrubCard, 1); Grid.SetRow(chartsGrid, 2);
        root.Children.Add(topCard); root.Children.Add(scrubCard); root.Children.Add(chartsGrid);
        Content = root;

        _playTimer.Tick += (_, _) =>
        {
            if (!_playing || _allBars.Count == 0) return;
            int step = _speed >= 20 ? 3 : 1;
            if (_cursor + step >= _allBars.Count)
            {
                SetFrame(_allBars.Count);
                StopPlay();
            }
            else SetFrame(_cursor + step);
        };
        DetachedFromVisualTree += (_, _) => StopPlay();
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _kline.IsGlassBackdrop = isGlass;
        _kline.IsLightTheme = isLight;
        _eqChart.IsGlassBackdrop = isGlass;
        _eqChart.IsLightTheme = isLight;
    }

    private void SetSpeed(int sp)
    {
        _speed = sp;
        foreach (var (k, b) in _speedBtns) UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == sp);
        _playTimer.Interval = TimeSpan.FromMilliseconds(sp switch { 20 => 28, 5 => 45, _ => 160 });
    }

    private void TogglePlay()
    {
        if (_allBars.Count < 25) { _ = LoadHistoryAsync(autoPlay: true); return; }
        if (_playing) StopPlay();
        else
        {
            if (_cursor >= _allBars.Count) _cursor = Math.Min(30, _allBars.Count);
            _playing = true;
            _btnPlay.Content = "⏸ 暂停";
            UiFactory.SetExclusiveClass(_btnPlay, "danger", "success", true);
            _playTimer.Start();
        }
    }

    private void StopPlay()
    {
        _playing = false;
        _playTimer.Stop();
        _btnPlay.Content = "▶ 播放";
        UiFactory.SetExclusiveClass(_btnPlay, "success", "danger", true);
    }

    public async Task LoadHistoryAsync(bool autoPlay = false)
    {
        StopPlay();
        string mkt = UiFactory.GetComboTag(_cmbMarket, "tradfi");
        string sym = (_txtSymbol.Text ?? "NVDA").Trim().ToUpperInvariant();
        string iv = UiFactory.GetComboTag(_cmbInterval, "1h");
        _kline.SetLoading(true, $"载入 {sym} ({iv}) 历史复盘数据…");

        var res = await _host.Api.GetAsync($"/api/terminal/klines?market={mkt}&symbol={Uri.EscapeDataString(sym)}&interval={iv}&limit=1000", suppressAuthEvent: true, timeoutSec: 20);
        _kline.SetLoading(false);
        if (!res.Ok)
        {
            _host.Notify($"载入复盘数据失败：{res.Error}", true);
            return;
        }
        var raw = res.Data.GetObj("klines").GetArr("candles");
        _allBars = raw.Select(c => new CandleBar(
            (long)(c.GetDouble("t", "ts", "time") ?? 0),
            c.GetDouble("o", "open") ?? 0,
            c.GetDouble("h", "high") ?? 0,
            c.GetDouble("l", "low") ?? 0,
            c.GetDouble("c", "close") ?? 0,
            c.GetDouble("v", "volume") ?? 0)).Where(b => b.Close > 0).ToList();

        if (_allBars.Count < 25)
        {
            _txtHud.Text = $"样本不足（仅 {_allBars.Count} 根）";
            return;
        }

        PrecomputeReplayEquity();
        _suppressSlider = true;
        _timelineSlider.Minimum = 25;
        _timelineSlider.Maximum = _allBars.Count;
        _suppressSlider = false;
        _kline.IntervalLabel = iv;
        SetFrame(Math.Min(40, _allBars.Count));
        if (autoPlay) TogglePlay();
    }

    private void PrecomputeReplayEquity()
    {
        _simEq = [];
        _simLabels = [];
        double eq = 10000.0;
        bool inLong = false;
        for (int i = 0; i < _allBars.Count; i++)
        {
            double maFast = AvgClose(i, 10);
            double maSlow = AvgClose(i, 25);
            if (i > 0 && inLong && _allBars[i - 1].Close > 0)
            {
                double ret = (_allBars[i].Close - _allBars[i - 1].Close) / _allBars[i - 1].Close;
                eq *= 1.0 + ret;
            }
            bool wantLong = i >= 25 && maFast > maSlow;
            if (wantLong != inLong)
            {
                eq *= 0.9996; // 4 bps fee+slippage friction
                inLong = wantLong;
            }
            _simEq.Add(eq);
            var dt = _allBars[i].Ts > 1_000_000_000
                ? DateTimeOffset.FromUnixTimeSeconds(_allBars[i].Ts).ToLocalTime().ToString("MM-dd HH:mm")
                : $"#{i}";
            _simLabels.Add(dt);
        }
    }

    private double AvgClose(int idx, int win)
    {
        int start = Math.Max(0, idx - win + 1);
        double s = 0;
        for (int k = start; k <= idx; k++) s += _allBars[k].Close;
        return s / (idx - start + 1);
    }

    private void SetFrame(int frame)
    {
        if (_allBars.Count < 25) return;
        _cursor = Math.Clamp(frame, 25, _allBars.Count);
        _suppressSlider = true;
        _timelineSlider.Value = _cursor;
        _suppressSlider = false;

        var slice = _allBars.Take(_cursor).ToList();
        _kline.SetCandles(slice, resetViewport: true);

        var eqSlice = _simEq.Take(_cursor).ToList();
        var lblSlice = _simLabels.Take(_cursor).ToList();
        double curEq = eqSlice[^1];
        double peak = eqSlice.Max();
        double ddPct = peak > 0 ? (peak - curEq) / peak * 100.0 : 0;
        double retPct = (curEq - 10000.0) / 100.0;
        _eqChart.SetData([new ChartSeries("复盘策略净值", Color.Parse(retPct >= 0 ? "#22C55E" : "#EF4444"), eqSlice, FillArea: true)], lblSlice, prefix: "$");

        var last = slice[^1];
        double ma10 = AvgClose(_cursor - 1, 10);
        double ma25 = AvgClose(_cursor - 1, 25);
        bool bull = ma10 > ma25;
        _txtHud.Text = $"帧 {_cursor}/{_allBars.Count} · {lblSlice[^1]} · O {last.Open:N2} H {last.High:N2} L {last.Low:N2} C {last.Close:N2}";
        _txtRegime.Text = bull ? "体制：多头趋势持仓" : "体制：空仓观望防御";
        _txtRegime.Foreground = new SolidColorBrush(Color.Parse(bull ? "#22C55E" : "#F59E0B"));
        _txtStats.Text = $"模拟收益 {retPct:+0.00;-0.00;0.00}% · 当前回撤 {ddPct:F2}% · 净值 ${curEq:N2}";
    }
}
