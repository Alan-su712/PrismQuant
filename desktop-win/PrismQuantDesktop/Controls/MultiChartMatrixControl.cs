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
    private readonly PrismApiClient _api;
    private readonly Action<string, string> _onOpenSingle;
    private readonly KlineChartControl[] _charts = new KlineChartControl[4];
    private readonly TextBlock[] _symTitles = new TextBlock[4];
    private readonly TextBlock[] _pxLabels = new TextBlock[4];
    private readonly TextBlock[] _chgLabels = new TextBlock[4];
    private readonly ComboBox[] _symCombos = new ComboBox[4];
    private readonly string[] _symbols = ["SPY", "QQQ", "NVDA", "AAPL"];
    private string _market = "tradfi";
    private string _interval = "1h";
    private bool _suppressCombo;
    private int _loadSeq;

    public MultiChartMatrixControl(PrismApiClient api, Action<string, string> onOpenSingle)
    {
        _api = api;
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

            var symTxt = new TextBlock { Text = _symbols[idx], FontSize = 12, FontWeight = FontWeight.Bold, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
            var pxTxt = new TextBlock { Text = "--", FontSize = 12, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0), Tag = "keep_locale" };
            var chgTxt = new TextBlock { Text = "", FontSize = 11, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 0, 0), Tag = "keep_locale" };
            _symTitles[idx] = symTxt;
            _pxLabels[idx] = pxTxt;
            _chgLabels[idx] = chgTxt;

            var cmb = new ComboBox { Width = 104, Height = 26, MinHeight = 26, FontSize = 11, VerticalAlignment = VerticalAlignment.Center };
            cmb.SelectionChanged += (_, _) =>
            {
                if (_suppressCombo) return;
                if (cmb.SelectedItem is ComboBoxItem ci && ci.Tag is string s && !string.IsNullOrEmpty(s))
                {
                    _symbols[idx] = s;
                    _symTitles[idx].Text = s;
                    _ = LoadCellAsync(idx, _loadSeq);
                }
            };
            _symCombos[idx] = cmb;

            var btnZoom = new Button { Content = "全屏", Classes = { "ghost" }, Padding = new Thickness(7, 2), FontSize = 10.5, Height = 24, VerticalAlignment = VerticalAlignment.Center };
            btnZoom.Click += (_, _) => _onOpenSingle(_market, _symbols[idx]);

            var hdrL = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            hdrL.Children.Add(symTxt); hdrL.Children.Add(pxTxt); hdrL.Children.Add(chgTxt);

            var hdrR = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            hdrR.Children.Add(cmb); hdrR.Children.Add(btnZoom);

            var hdrGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            Grid.SetColumn(hdrL, 0); Grid.SetColumn(hdrR, 1);
            hdrGrid.Children.Add(hdrL); hdrGrid.Children.Add(hdrR);

            var hdrBar = new Border { Classes = { "pane-header" }, Height = 34, Child = hdrGrid };
            hdrBar.PointerPressed += (_, e) =>
            {
                if (e.ClickCount >= 2) _onOpenSingle(_market, _symbols[idx]);
            };

            var cellGrid = new Grid { RowDefinitions = new RowDefinitions("34,*") };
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
            ? watchSymbols.ToList()
            : (market == "crypto"
                ? new List<string> { "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT" }
                : new List<string> { "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "AVGO", "MU" });

        _suppressCombo = true;
        try
        {
            for (int i = 0; i < 4; i++)
            {
                if (mktChanged || !pool.Contains(_symbols[i], StringComparer.OrdinalIgnoreCase))
                    _symbols[i] = pool[Math.Min(i, pool.Count - 1)];

                _symTitles[i].Text = _symbols[i];
                var cb = _symCombos[i];
                cb.Items.Clear();
                int selIdx = 0;
                for (int k = 0; k < pool.Count; k++)
                {
                    cb.Items.Add(new ComboBoxItem { Content = pool[k], Tag = pool[k] });
                    if (string.Equals(pool[k], _symbols[i], StringComparison.OrdinalIgnoreCase)) selIdx = k;
                }
                cb.SelectedIndex = selIdx;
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
        string ck = BackgroundWarmupService.KlineCacheKey(m, s, iv);
        bool showedCache = false;
        if (DesktopCacheService.TryGet(ck, out var cachedKo, out _))
        {
            var cko = cachedKo.GetObj("klines");
            if (cko.ValueKind != JsonValueKind.Object) cko = cachedKo;
            var cbars = ParseCandles(cko.GetArr("candles"));
            if (cbars.Count > 0)
            {
                RenderCell(idx, cbars, cko.GetDouble("change_pct"), iv);
                showedCache = true;
            }
        }
        if (!showedCache)
            _charts[idx].SetLoading(true, LocaleService.T($"加载 {s} ({iv})…", $"Loading {s} ({iv})..."));

        var res = await _api.GetAsync($"/api/terminal/klines?market={Uri.EscapeDataString(m)}&symbol={Uri.EscapeDataString(s)}&interval={Uri.EscapeDataString(iv)}&limit=180", suppressAuthEvent: true, timeoutSec: 20);
        if (seq != _loadSeq || !res.Ok) { _charts[idx].SetLoading(false); return; }
        DesktopCacheService.Set(ck, res.Data);
        var ko = res.Data.GetObj("klines");
        var bars = ParseCandles(ko.GetArr("candles"));
        if (bars.Count > 0)
            RenderCell(idx, bars, ko.GetDouble("change_pct"), iv);
        else
            _charts[idx].SetLoading(false);
    }

    private void RenderCell(int idx, List<CandleBar> bars, double? changePct, string iv)
    {
        _charts[idx].IntervalLabel = iv;
        _charts[idx].SetCandles(bars, resetViewport: true);
        double last = bars[^1].Close;
        double chg = changePct ?? (bars.Count >= 2 && bars[0].Open > 0 ? (last - bars[0].Open) / bars[0].Open * 100.0 : 0);
        _pxLabels[idx].Text = JsonExt.FmtPx(last);
        _chgLabels[idx].Text = $"{(chg >= 0 ? "+" : "")}{chg:F2}%";
        var brush = UiFactory.ResBrush(chg >= 0 ? "GainBrush" : "LossBrush", chg >= 0 ? "#22C55E" : "#EF4444");
        _pxLabels[idx].Foreground = brush;
        _chgLabels[idx].Foreground = brush;
    }

    private static List<CandleBar> ParseCandles(List<JsonElement> raw) =>
        raw.Select(c => new CandleBar(
            (long)(c.GetDouble("t", "ts", "time") ?? 0),
            c.GetDouble("o", "open") ?? 0,
            c.GetDouble("h", "high") ?? 0,
            c.GetDouble("l", "low") ?? 0,
            c.GetDouble("c", "close") ?? 0,
            c.GetDouble("v", "volume") ?? 0)).ToList();
}
