using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 桌面端专属：同花顺式「多股同列 2×2 四屏共振矩阵」。
/// 支持同屏实时查看 4 只美股或加密标的 K 线、统一周期联动、每格独立换股、双击任意一格全屏切入单图交易。
/// </summary>
public sealed class MultiChartMatrixControl : UserControl
{
    private readonly WorkstationHost _host;
    private readonly int[] _cellVersions = new int[4];
    private readonly Action<string, string> _onOpenSingle;
    private readonly KlineChartControl[] _charts = new KlineChartControl[4];
    private readonly TextBlock[] _pxLabels = new TextBlock[4];
    private readonly TextBlock[] _chgLabels = new TextBlock[4];
    private readonly ComboBox[] _symCombos = new ComboBox[4];
    private readonly string[] _symbols = ["SPY", "QQQ", "NVDA", "AAPL"];
    private string _market = "tradfi";
    private string _interval = "1h";
    private IReadOnlyList<string> _choices = [];
    private bool _suppressCombo;
    private int _loadSeq;

    public MultiChartMatrixControl(WorkstationHost host, Action<string, string> onOpenSingle)
    {
        _host = host;
        _onOpenSingle = onOpenSingle;

        var grid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,8,*"),
            RowDefinitions = new RowDefinitions("*,8,*"),
        };

        for (int i = 0; i < 4; i++)
        {
            int idx = i;
            var chart = new KlineChartControl { ShowMa20 = true, ShowEma50 = false, ShowMacd = false, ShowRsi = false, ShowBoll = false };
            _charts[idx] = chart;

            chart.CrosshairTimeChanged += time =>
            {
                foreach (var peer in _charts)
                    if (peer != chart) peer.SetLinkedCrosshair(time);
            };

            var pxTxt = new TextBlock { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0), Tag = "keep_locale" };
            var chgTxt = new TextBlock { Text = "", FontSize = UiScale.Caption, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 0, 0), Tag = "keep_locale" };
            _pxLabels[idx] = pxTxt;
            _chgLabels[idx] = chgTxt;

            var cmb = new ComboBox { Width = UiScale.Control * 4, Height = UiScale.DenseRow, MinHeight = UiScale.DenseRow, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
            cmb.SelectionChanged += (_, _) =>
            {
                if (_suppressCombo) return;
                if (cmb.SelectedItem is string s && !string.IsNullOrEmpty(s))
                {
                    _symbols[idx] = s;
                    _ = LoadCellAsync(idx, _loadSeq);
                }
            };
            _symCombos[idx] = cmb;

            var btnZoom = new Button { Content = "全屏", Classes = { "ghost" }, Padding = new Thickness(7, 2), FontSize = UiScale.Micro, Height = UiScale.CompactControl, VerticalAlignment = VerticalAlignment.Center };
            btnZoom.Click += (_, _) => _onOpenSingle(_market, _symbols[idx]);

            var hdrL = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
            hdrL.Children.Add(cmb); hdrL.Children.Add(pxTxt); hdrL.Children.Add(chgTxt);


            var hdrGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            Grid.SetColumn(hdrL, 0); Grid.SetColumn(btnZoom, 1);
            hdrGrid.Children.Add(hdrL); hdrGrid.Children.Add(btnZoom);

            var hdrBar = new Border { Classes = { "pane-header" }, Height = UiScale.Tab, Child = hdrGrid };
            hdrBar.PointerPressed += (_, e) =>
            {
                if (e.ClickCount >= 2) _onOpenSingle(_market, _symbols[idx]);
            };

            var cellGrid = new Grid { RowDefinitions = new RowDefinitions($"{UiScale.Tab},*") };
            Grid.SetRow(hdrBar, 0); Grid.SetRow(chart, 1);
            cellGrid.Children.Add(hdrBar); cellGrid.Children.Add(chart);

            var cellPane = new Border { Classes = { "bento-pane" }, Child = cellGrid };
            Grid.SetRow(cellPane, idx / 2 == 0 ? 0 : 2);
            Grid.SetColumn(cellPane, idx % 2 == 0 ? 0 : 2);
            grid.Children.Add(cellPane);
        }

        Content = grid;
    }

    public void ApplyTheme(bool isLight, bool isGlass)
    {
        foreach (var ch in _charts)
        {
            ch.IsGlassBackdrop = isGlass;
            ch.IsLightTheme = isLight;
        }
    }

    public void ApplyFont(string cssFont)
    {
        foreach (var ch in _charts) ch.ApplyFont(cssFont);
    }

    public async Task LoadMatrixAsync(string market, string interval, IReadOnlyList<string> watchSymbols)
    {
        bool mktChanged = !string.Equals(_market, market, StringComparison.OrdinalIgnoreCase);
        _market = market;
        _interval = interval;
        int seq = ++_loadSeq;

        var pool = watchSymbols.Count >= 4
            ? (watchSymbols.SequenceEqual(_choices) ? _choices : watchSymbols.ToList())
            : (market == "crypto"
                ? new List<string> { "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT" }
                : new List<string> { "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "AVGO", "MU" });

        bool rebuild = !ReferenceEquals(pool, _choices) && !_choices.SequenceEqual(pool);
        if (rebuild) _choices = pool;
        _suppressCombo = true;
        try
        {
            for (int i = 0; i < 4; i++)
            {
                if (mktChanged || !pool.Contains(_symbols[i], StringComparer.OrdinalIgnoreCase))
                    _symbols[i] = pool[Math.Min(i, pool.Count - 1)];

                var cb = _symCombos[i];
                if (rebuild) cb.ItemsSource = pool;
                if (rebuild || mktChanged) cb.SelectedItem = pool.First(symbol => string.Equals(symbol, _symbols[i], StringComparison.OrdinalIgnoreCase));
            }
        }
        finally { _suppressCombo = false; }

        await Task.WhenAll(
            LoadCellAsync(0, seq),
            LoadCellAsync(1, seq),
            LoadCellAsync(2, seq),
            LoadCellAsync(3, seq));
    }

    private async Task LoadCellAsync(int idx, int seq)
    {
        string m = _market, s = _symbols[idx], iv = _interval;
        var channel = _host.SymbolChannel(m, s);
        int version = ++_cellVersions[idx];
        string ck = channel.CandleKey(s, iv);
        bool showedCache = false;
        if (DesktopCacheService.TryGet(ck, out var cachedKo, out _) && channel.AcceptsCandles(cachedKo, s, iv))
        {
            var cko = cachedKo.GetObj("klines");
            if (cko.ValueKind != JsonValueKind.Object) cko = cachedKo;
            var cbars = DesktopCacheService.ChartBars(ck, cachedKo, cko);
            if (cbars.Count > 0)
            {
                RenderCell(idx, cbars, cko.GetDouble("change_pct"), iv);
                showedCache = true;
            }
        }
        if (!showedCache)
        {
            _charts[idx].SetCandles([]);
            _pxLabels[idx].Text = _chgLabels[idx].Text = "—";
            _charts[idx].SetLoading(true, $"加载 {s} · {iv}");
        }
        if (showedCache && DesktopCacheService.IsFresh(ck, TimeSpan.FromSeconds(4))) return;
        var res = await _host.Api.GetAsync(channel.CandleUrl(s, iv, 180), suppressAuthEvent: true, timeoutSec: 20);
        if (seq != _loadSeq || version != _cellVersions[idx] || channel != _host.SymbolChannel(m, s) || ck != channel.CandleKey(s, iv)) return;
        if (!res.Ok || !channel.AcceptsCandles(res.Data, s, iv))
        {
            _charts[idx].SetLoading(false);
            return;
        }
        DesktopCacheService.Set(ck, res.Data);
        var ko = res.Data.GetObj("klines");
        if (ko.ValueKind != JsonValueKind.Object) ko = res.Data;
        var bars = DesktopCacheService.ParseChart(ko);
        if (bars.Count > 0)
            RenderCell(idx, bars, ko.GetDouble("change_pct"), iv, showedCache);
        else
            _charts[idx].SetLoading(false);
    }

    private void RenderCell(int idx, List<CandleBar> bars, double? changePct, string iv, bool merge = false)
    {
        _charts[idx].IntervalLabel = iv;
        if (merge) _charts[idx].MergeSyncedCandles(bars);
        else _charts[idx].SetCandles(bars, resetViewport: true);
        ToolTip.SetTip(_symCombos[idx], _charts[idx].HasSupplement
            ? LocaleService.T("嘉信 + Robinhood", "Schwab + Robinhood") : null);
        double last = bars[^1].Close;
        _pxLabels[idx].Text = QuoteDisplay.Price(last);
        _chgLabels[idx].Text = QuoteDisplay.Change(changePct);
        var brush = UiFactory.ResBrush(changePct is null or 0 ? "TextPrimaryBrush" : changePct > 0 ? "GainBrush" : "LossBrush");
        _pxLabels[idx].Foreground = brush;
        _chgLabels[idx].Foreground = brush;
    }


}
